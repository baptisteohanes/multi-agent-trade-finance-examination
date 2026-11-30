"""CS22 phase-0 probe: the `ops-runner` Container Apps Job (runs INSIDE the VNet, as the user-assigned identity that is the SQL Entra administrator).

Why it exists: the operator machine cannot reach the private data planes (SQL, Key Vault, Blob), so schema, SQL users, blob upload and data-plane checks run here.
One execution = one mode (env OPS_MODE). Output goes to the console only (read back from Log Analytics) as correlation-tagged lines:
    OPS[<corr>] LOG <text>          progress
    OPS[<corr>] RESULT <json>       exactly one, last
No token, secret or request body is ever printed. Modes: ping | sql-exec | blob-put | kv-sign-check | net-check.
Standard library plus pyodbc (Microsoft ODBC Driver 18 is in the image). Probe code: not production.
"""
import base64
import hashlib
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request

import netcheck

CORR = os.environ.get("OPS_CORR", "none")


def _emit(kind, payload):
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    print(f"OPS[{CORR}] {kind} {text}", flush=True)


def log(msg):
    _emit("LOG", str(msg)[:400])


def token(resource):
    """Managed-identity token for the job's user-assigned identity (Container Apps identity endpoint). Never printed."""
    url = f"{os.environ['IDENTITY_ENDPOINT']}?resource={resource}&api-version=2019-08-01"
    cid = os.environ.get("OPS_CLIENT_ID")
    if cid:
        url += f"&client_id={cid}"
    req = urllib.request.Request(url, headers={"X-IDENTITY-HEADER": os.environ["IDENTITY_HEADER"]})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        return json.loads(r.read())["access_token"]


def claims_of(tok):
    payload = tok.split(".")[1]
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return {k: data.get(k) for k in ("aud", "iss", "ver", "tid", "oid", "idtyp") if k in data}


def http(method, url, tok, headers=None, data=None, timeout=60):
    h = {"Authorization": f"Bearer {tok}"}
    h.update(headers or {})
    req = urllib.request.Request(url, method=method, headers=h, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def sql_connect(database):
    import pyodbc  # noqa: PLC0415

    t = token("https://database.windows.net/").encode("utf-16-le")
    ts = struct.pack(f"<I{len(t)}s", len(t), t)
    fqdn = os.environ["SQL_SERVER_FQDN"]
    cs = f"Driver={{ODBC Driver 18 for SQL Server}};Server=tcp:{fqdn},1433;Database={database};Encrypt=yes;TrustServerCertificate=no;Connection Timeout=120"
    return pyodbc.connect(cs, attrs_before={1256: ts}, autocommit=True, timeout=120)  # 1256 = SQL_COPT_SS_ACCESS_TOKEN


def mode_ping():
    c = claims_of(token("https://management.azure.com/"))
    return {"ok": True, "identity": {k: c.get(k) for k in ("oid", "tid", "idtyp")}}


def mode_sql_exec():
    """Runs the T-SQL in OPS_SQL_B64 (batches separated by a line containing only GO) as the SQL administrator. Prints the first rows of result sets, never secrets."""
    sql = base64.b64decode(os.environ["OPS_SQL_B64"]).decode("utf-8")
    database = os.environ.get("OPS_DATABASE") or os.environ["SQL_DATABASE"]
    batches = [b.strip() for b in re.split(r"^\s*GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE) if b.strip()]
    t0 = time.time()
    conn = sql_connect(database)
    connect_s = round(time.time() - t0, 1)
    results = []
    ok = True
    cur = conn.cursor()
    for i, b in enumerate(batches, 1):
        entry = {"batch": i}
        try:
            cur.execute(b)
            if cur.description:
                cols = [d[0] for d in cur.description]
                entry["columns"] = cols
                entry["rows"] = [[str(v) for v in row] for row in cur.fetchmany(20)]
            else:
                entry["rowcount"] = cur.rowcount
            entry["ok"] = True
        except Exception as exc:  # noqa: BLE001
            entry["ok"] = False
            entry["error"] = str(exc)[:300]
            ok = False
        results.append(entry)
        log(f"batch {i}/{len(batches)} ok={entry['ok']}")
    conn.close()
    return {"ok": ok, "database": database, "connectSeconds": connect_s, "batches": results}


def mode_blob_put():
    """Uploads the evidence blob through the storage private endpoint (the container carries the unlocked immutability policy)."""
    account = os.environ["BLOB_ACCOUNT"]
    url = f"https://{account}.blob.core.windows.net/evidence/probe-evidence.txt"
    tok = token("https://storage.azure.com/")
    body = b"CS22 probe blob under an unlocked time-based retention policy."
    st, _, _ = http("PUT", url, tok, {"x-ms-version": "2023-11-03", "x-ms-blob-type": "BlockBlob", "Content-Type": "text/plain"}, body)
    st2, hdr, _ = http("HEAD", url, tok, {"x-ms-version": "2023-11-03"})
    imm = {k: v for k, v in hdr.items() if k.lower().startswith("x-ms-immutability")}
    return {"ok": st in (200, 201) and st2 == 200, "putStatus": st, "headStatus": st2, "immutabilityHeaders": imm, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}


def mode_kv_sign_check():
    """Data-plane Key Vault calls from inside the VNet with the job identity (Key Vault Crypto User on the key): read the key and sign ES256."""
    kv = os.environ["KV_URI"].rstrip("/")
    name = os.environ["KEY_NAME"]
    tok = token("https://vault.azure.net/")
    st, _, raw = http("GET", f"{kv}/keys/{name}?api-version=7.4", tok)
    out = {"readKeyStatus": st}
    if st != 200:
        out.update(ok=False, error=raw.decode("utf-8", "replace")[:200])
        return out
    kid = json.loads(raw)["key"]["kid"]
    digest = base64.urlsafe_b64encode(hashlib.sha256(b"cs22-ops-runner").digest()).rstrip(b"=").decode()
    st2, _, _ = http("POST", f"{kid}/sign?api-version=7.4", tok, {"Content-Type": "application/json"}, json.dumps({"alg": "ES256", "value": digest}).encode())
    out.update(signStatus=st2, ok=(st2 == 200))
    return out


def mode_net_check():
    spec = json.loads(base64.b64decode(os.environ["OPS_TARGETS_B64"]).decode("utf-8"))
    rows = netcheck.check_targets(spec.get("targets"))
    egress = netcheck.check_egress(spec.get("egress"))
    s = netcheck.summarize(rows, egress)
    return {"ok": s["allPrivateAndConnected"] and s["allEgressReachable"], "summary": s, "targets": rows, "egress": egress}


MODES = {"ping": mode_ping, "sql-exec": mode_sql_exec, "blob-put": mode_blob_put, "kv-sign-check": mode_kv_sign_check, "net-check": mode_net_check}

if __name__ == "__main__":
    mode = os.environ.get("OPS_MODE", "ping")
    t_start = time.time()
    try:
        log(f"mode {mode} started")
        result = MODES[mode]()
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    result["mode"] = mode
    result["seconds"] = round(time.time() - t_start, 1)
    _emit("RESULT", result)
    sys.exit(0 if result.get("ok") else 1)
