"""Best-effort unattended sign-in for probe PR-09 when the password flow is blocked (MFA / Conditional Access / ROPC disabled).

Drives a headless Chromium through the authorization-code + PKCE flow with prompt=login for the throwaway probe user, captures the code on a loopback listener,
exchanges it and prints ONE JSON line with claim NAMES and auth_time facts only (never a token or password). The password arrives in the environment variable
PROBE_USER_PASSWORD (set by the calling script for this process only). Playwright is NOT installed by the probe scripts: `pip install playwright` and
`playwright install chromium` are the deployer's decision. If an MFA challenge appears, the result says so and the method is not available.
Untested against the sandbox tenant: treat a failure as "use recorded interactive runs".
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def claims(jwt):
    p = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


class Capture(BaseHTTPRequestHandler):
    result = {}

    def do_GET(self):  # noqa: N802
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        Capture.result = {k: v[0] for k, v in q.items()}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--client-id", required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--upn", required=True)
    a = ap.parse_args()
    pw = os.environ.get("PROBE_USER_PASSWORD")
    if not pw:
        print(json.dumps({"ok": False, "reason": "PROBE_USER_PASSWORD not set"}))
        return
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(json.dumps({"ok": False, "reason": "playwright is not installed (pip install playwright; playwright install chromium) - not installed by the probe scripts"}))
        return
    import requests

    server = HTTPServer(("127.0.0.1", 0), Capture)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    verifier = b64u(secrets.token_bytes(48))
    challenge = b64u(hashlib.sha256(verifier.encode()).digest())
    state = b64u(secrets.token_bytes(12))
    redirect = f"http://localhost:{port}"
    q = {"client_id": a.client_id, "response_type": "code", "redirect_uri": redirect, "response_mode": "query", "scope": a.scope, "prompt": "login",
         "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    url = f"https://login.microsoftonline.com/{a.tenant}/oauth2/v2.0/authorize?" + urllib.parse.urlencode(q)
    out = {"ok": False}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url)
        try:
            page.fill("input[name=loginfmt]", a.upn, timeout=20000)
            page.click("#idSIButton9")
            page.fill("input[name=passwd]", pw, timeout=20000)
            page.click("#idSIButton9")
            for _ in range(10):  # "Stay signed in?" and similar interstitials
                if Capture.result:
                    break
                body = page.content().lower()
                if "approve sign in" in body or "verify your identity" in body or "more information required" in body:
                    out["reason"] = "mfa-challenge-blocks-unattended-sign-in"
                    break
                for sel in ("#idBtn_Back", "#idSIButton9"):
                    if page.locator(sel).count():
                        page.click(sel)
                        break
                time.sleep(2)
        except Exception as exc:  # noqa: BLE001
            out["reason"] = f"browser-step-failed: {type(exc).__name__}"
        browser.close()
    code = Capture.result.get("code")
    if code and Capture.result.get("state") == state:
        r = requests.post(f"https://login.microsoftonline.com/{a.tenant}/oauth2/v2.0/token", timeout=30,
                          data={"client_id": a.client_id, "grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": verifier, "scope": a.scope})
        if r.status_code == 200:
            c = claims(r.json()["access_token"])
            out.update(ok=True, claimNames=sorted(c.keys()), authTimePresent="auth_time" in c, roles=c.get("roles"), authTimeAgeSeconds=int(time.time() - c["auth_time"]) if "auth_time" in c else None)
        else:
            out["reason"] = f"token-exchange-http-{r.status_code}"
    elif "reason" not in out:
        out["reason"] = Capture.result.get("error_description", "no authorization code received")[:200]
    print(json.dumps(out))


if __name__ == "__main__":
    sys.exit(main())
