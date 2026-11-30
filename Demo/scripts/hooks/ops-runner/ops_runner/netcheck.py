"""``net-check`` mode (optional diagnostic): do the private names resolve to private addresses and does TCP connect? Facts only: no authenticated call, no token, no body.

ORIGIN: adapted from Demo/scripts/probes/echo/netcheck.py (G0-proven, PR-11). Changes: hostnames are validated (they come from job arguments), the default target list is built from the
job's static environment, and the probe-only egress list is optional.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Mapping

from .context import ArgumentError, Settings

_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def _is_private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def default_targets(settings: Settings, key_vault_host: str | None = None) -> list[dict[str, Any]]:
    """The five private FQDNs of interfaces section 21: SQL, blob, queue, table (+ Key Vault when its host name is passed as an argument)."""
    targets: list[dict[str, Any]] = []
    if settings.sql_server:
        targets.append({"name": "sql", "host": settings.sql_server, "port": 1433})
    if settings.storage_account:
        for svc in ("blob", "queue", "table"):
            targets.append({"name": svc, "host": f"{settings.storage_account}.{svc}.core.windows.net", "port": 443})
    if key_vault_host:
        targets.append({"name": "keyvault", "host": key_vault_host, "port": 443})
    return targets


def validate_targets(targets: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for t in targets:
        host = str(t.get("host", "")).lower()
        port = int(t.get("port", 443))
        if not _HOST.match(host) or port not in (443, 1433):
            raise ArgumentError("net-check target is not an allowed host name and port (443 or 1433)")
        out.append({"name": str(t.get("name", host))[:40], "host": host, "port": port})
    return out


def check_targets(targets: list[dict[str, Any]], timeout: float = 6.0) -> list[dict[str, Any]]:
    rows = []
    for t in targets:
        row: dict[str, Any] = {"name": t["name"], "host": t["host"], "port": t["port"]}
        try:
            infos = socket.getaddrinfo(t["host"], None, type=socket.SOCK_STREAM)
            ips = sorted({i[4][0] for i in infos})
            row["ips"] = ips
            row["private"] = bool(ips) and all(_is_private(i) for i in ips)
        except Exception as exc:  # noqa: BLE001
            row["resolveError"] = f"{type(exc).__name__}"
            rows.append(row)
            continue
        try:
            t0 = time.time()
            s = socket.create_connection((ips[0], t["port"]), timeout=timeout)
            s.close()
            row["tcpConnect"] = True
            row["tcpMs"] = int((time.time() - t0) * 1000)
        except Exception as exc:  # noqa: BLE001
            row["tcpConnect"] = False
            row["tcpError"] = type(exc).__name__
        rows.append(row)
    return rows


def check_egress(urls: list[Mapping[str, str]], timeout: float = 15.0) -> list[dict[str, Any]]:
    rows = []
    for u in urls:
        url = str(u.get("url", ""))
        if not re.match(r"^https://[a-z0-9.-]+(/[A-Za-z0-9._~/-]*)?$", url):
            raise ArgumentError("net-check egress URL must be a plain https URL")
        row: dict[str, Any] = {"name": str(u.get("name", url))[:40], "url": url}
        try:
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "cs22-ops-runner"})
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - validated https URL
                row["status"] = r.status
        except urllib.error.HTTPError as exc:
            row["status"] = exc.code
        except Exception as exc:  # noqa: BLE001
            row["status"] = None
            row["error"] = type(exc).__name__
        row["reachable"] = row.get("status") is not None
        rows.append(row)
    return rows


def summarize(targets_rows: list[dict[str, Any]], egress_rows: list[dict[str, Any]]) -> dict[str, bool]:
    return {
        "allPrivateAndConnected": bool(targets_rows) and all(r.get("private") and r.get("tcpConnect") for r in targets_rows),
        "allEgressReachable": (not egress_rows) or all(r.get("reachable") for r in egress_rows),
    }
