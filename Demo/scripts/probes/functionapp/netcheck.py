"""CS22 phase-0 probe: private-network checks shared by the echo Container App (/netcheck), the ops-runner job (net-check mode) and the Function app (/api/netcheck).

This file exists in two identical copies (echo/ and functionapp/) because the three callers are deployed separately. It returns FACTS only (addresses, ports,
HTTP status codes, error class names): never a token, header, body or secret. Standard library only. Probe code: not production.
"""
import ipaddress
import socket
import time
import urllib.error
import urllib.request


def _is_private(ip):
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def check_targets(targets, timeout=6):
    """For each {name, host, port}: does the name resolve to a PRIVATE address (private DNS zone linked) and does TCP connect?"""
    rows = []
    for t in targets or []:
        host = t["host"]
        port = int(t.get("port", 443))
        row = {"name": t.get("name", host), "host": host, "port": port}
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            ips = sorted({i[4][0] for i in infos})
            row["ips"] = ips
            row["private"] = bool(ips) and all(_is_private(i) for i in ips)
        except Exception as exc:  # noqa: BLE001
            row["resolveError"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            rows.append(row)
            continue
        try:
            t0 = time.time()
            s = socket.create_connection((ips[0], port), timeout=timeout)
            s.close()
            row["tcpConnect"] = True
            row["tcpMs"] = int((time.time() - t0) * 1000)
        except Exception as exc:  # noqa: BLE001
            row["tcpConnect"] = False
            row["tcpError"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        rows.append(row)
    return rows


def check_egress(urls, timeout=15):
    """Outbound internet egress: any HTTP answer (even 401 or 404) means the endpoint was reached from inside the VNet."""
    rows = []
    for u in urls or []:
        row = {"name": u.get("name", u["url"]), "url": u["url"]}
        try:
            req = urllib.request.Request(u["url"], method="GET", headers={"User-Agent": "cs22-probe"})
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
                row["status"] = r.status
        except urllib.error.HTTPError as exc:
            row["status"] = exc.code
        except Exception as exc:  # noqa: BLE001
            row["status"] = None
            row["error"] = f"{type(exc).__name__}: {str(exc)[:140]}"
        row["reachable"] = row.get("status") is not None
        rows.append(row)
    return rows


def summarize(targets_rows, egress_rows):
    return {
        "allPrivateAndConnected": bool(targets_rows) and all(r.get("private") and r.get("tcpConnect") for r in targets_rows),
        "allEgressReachable": bool(egress_rows) and all(r.get("reachable") for r in egress_rows),
    }
