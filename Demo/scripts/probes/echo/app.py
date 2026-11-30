"""CS22 phase-0 probe: tiny echo REST app for Container Apps (stands in for the mcp-adapters / sim-* apps).

It proves two links in their final shape and returns CLAIM NAMES AND ROLES ONLY (never a token):
  * APIM managed identity -> Container App behind Easy Auth: POST /<anything> is served only when the caller holds app role Svc.Apim.
  * Function app managed identity -> Container App -> Azure SQL with the Container App's own managed identity (Entra-only, pyodbc access token) THROUGH THE SQL PRIVATE ENDPOINT:
    GET /sql is served only when the caller holds app role Svc.Workflow.
  * POST /netcheck (role Svc.Workflow): private DNS resolution, TCP connect and outbound egress seen from inside the VNet (PR-11).
Easy Auth (platform built-in authentication) already refused unauthenticated requests with 401 before this code runs; role checks are in code
because Easy Auth does not check app roles. Standard library plus pyodbc only. Probe code: not production.
"""
import base64
import json
import os
import struct
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import netcheck

SQL_FQDN = os.environ.get("SQL_SERVER_FQDN", "")
SQL_DB = os.environ.get("SQL_DATABASE", "")


def caller_roles(headers):
    """Reads the Easy Auth principal header. Returns (roles, claim_types) without exposing token material."""
    raw = headers.get("X-MS-CLIENT-PRINCIPAL")
    if not raw:
        return [], []
    try:
        principal = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)))
    except Exception:  # noqa: BLE001
        return [], []
    claims = principal.get("claims", [])
    roles = [c.get("val") for c in claims if c.get("typ") in ("roles", "http://schemas.microsoft.com/ws/2008/06/identity/claims/role")]
    return roles, sorted({c.get("typ") for c in claims})


def mi_token(resource):
    endpoint = os.environ["IDENTITY_ENDPOINT"]
    req = urllib.request.Request(f"{endpoint}?resource={resource}&api-version=2019-08-01", headers={"X-IDENTITY-HEADER": os.environ["IDENTITY_HEADER"]})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())["access_token"]


def sql_probe():
    """Connects with the app's managed identity token (SQL user created by the ops-runner with CREATE USER ... WITH SID, TYPE = E) through the SQL private endpoint."""
    import pyodbc  # imported lazily so /healthz works even if the driver is missing

    result = {"startedUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    t0 = time.time()
    token = mi_token("https://database.windows.net/").encode("utf-16-le")
    token_struct = struct.pack(f"<I{len(token)}s", len(token), token)
    conn_str = f"Driver={{ODBC Driver 18 for SQL Server}};Server=tcp:{SQL_FQDN},1433;Database={SQL_DB};Encrypt=yes;TrustServerCertificate=no;Connection Timeout=120"
    conn = pyodbc.connect(conn_str, attrs_before={1256: token_struct}, timeout=120)  # 1256 = SQL_COPT_SS_ACCESS_TOKEN
    result["connectSeconds"] = round(time.time() - t0, 1)
    cur = conn.cursor()
    cur.execute("SELECT SUSER_SNAME(), CAST(SERVERPROPERTY('Edition') AS nvarchar(100)), CAST(DATABASEPROPERTYEX(DB_NAME(), 'ServiceObjective') AS nvarchar(100)), IS_MEMBER('db_datareader')")
    row = cur.fetchone()
    result.update({"loginName": row[0], "edition": row[1], "serviceObjective": row[2], "isDataReader": row[3], "authenticatedWithManagedIdentityToken": True})
    # Ledger-table support on serverless is checked by the ops-runner (SQL administrator); this app is a plain reader, not db_owner.
    conn.close()
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "probe-echo/1"

    def log_message(self, fmt, *args):  # never log headers or bodies
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method):
        roles, claim_types = caller_roles(self.headers)
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self._send(200, {"status": "ok"})
        if method == "GET" and path == "/sql":
            if "Svc.Workflow" not in roles:
                return self._send(403, {"error": "role Svc.Workflow required", "rolesSeen": roles})
            try:
                return self._send(200, sql_probe())
            except Exception as exc:  # noqa: BLE001
                return self._send(500, {"error": str(exc)[:500]})
        if method == "POST" and path == "/netcheck":
            if "Svc.Workflow" not in roles:
                return self._send(403, {"error": "role Svc.Workflow required", "rolesSeen": roles})
            length = int(self.headers.get("Content-Length") or 0)
            spec = json.loads(self.rfile.read(length) or b"{}")
            rows = netcheck.check_targets(spec.get("targets"))
            egress = netcheck.check_egress(spec.get("egress"))
            return self._send(200, {"summary": netcheck.summarize(rows, egress), "targets": rows, "egress": egress})
        if method == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)  # body is never stored or echoed
            if "Svc.Apim" not in roles:
                return self._send(403, {"error": "role Svc.Apim required", "rolesSeen": roles})
            op = path.rstrip("/").split("/")[-1]
            return self._send(200, {"probe": "ok", "operation": op, "callerRoles": roles, "claimTypes": claim_types,
                                    "presentation_ref": "PROBE-1", "documents": []})
        return self._send(404, {"error": "not found"})

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()
