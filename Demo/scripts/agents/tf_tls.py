"""TLS key-exchange groups of the OPERATOR-SIDE Python clients (DEV-005).

OpenSSL 3.5 offers a hybrid post-quantum key share by default. Part of the regional Azure AI front end (`*.services.ai.azure.com`, `*.api.cognitive.microsoft.com`) drops that larger
ClientHello: about 90 % of the Python handshakes from the operator machine ended in `SSLEOFError: UNEXPECTED_EOF_WHILE_READING`, and the same Python restricted to classical
groups connected every time. TLS verification stays ON; only the key-exchange groups that the client offers are restricted.

Mechanism: `OPENSSL_CONF` -> `openssl-groups.cnf` (next to this file; `Groups = $ENV::TF_TLS_GROUPS`). OpenSSL reads it when a client creates its SSL context, so it covers requests / urllib3 /
urllib / http.client / httpx / azure-core / azure-identity / msal at once, with no per-library adapter. The PowerShell wrappers (hooks/lib/TlsGroups.ps1) set the same variables for the child
process; `apply()` does it for a script started by hand. TF_TLS_GROUPS: default `X25519:P-256`; `off`, `default`, `none` or `0` = OpenSSL defaults. Never applied inside Azure compute
(Container Apps, Functions, Kubernetes): these scripts are not in the images, and the guard below makes a stray call a no-op.
"""
from __future__ import annotations

import os
import re
import ssl
from pathlib import Path
from typing import MutableMapping

DEFAULT_GROUPS = "X25519:P-256"
CONFIG_PATH = Path(__file__).resolve().with_name("openssl-groups.cnf")
_OFF = {"off", "default", "none", "0", "disabled", "false"}
_GROUPS = re.compile(r"^[A-Za-z0-9_.\-]+(:[A-Za-z0-9_.\-]+)*$")
_AZURE_VARS = ("CONTAINER_APP_NAME", "CONTAINER_APP_JOB_NAME", "CONTAINER_APP_REPLICA_NAME", "FUNCTIONS_WORKER_RUNTIME", "WEBSITE_SITE_NAME", "KUBERNETES_SERVICE_HOST")


def in_azure(environ: MutableMapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return any(env.get(n) for n in _AZURE_VARS)


def configured_groups(environ: MutableMapping[str, str] | None = None) -> str:
    """TF_TLS_GROUPS, default `X25519:P-256`; '' when it says off. A malformed value is an error (it ends up in an OpenSSL config)."""
    env = os.environ if environ is None else environ
    raw = str(env.get("TF_TLS_GROUPS", "")).strip()
    if not raw:
        return DEFAULT_GROUPS
    if raw.lower() in _OFF:
        return ""
    if not _GROUPS.match(raw):
        raise ValueError(f"TF_TLS_GROUPS '{raw}' is not a colon-separated list of TLS group names (for example X25519:P-256), or off")
    return raw


def apply(environ: MutableMapping[str, str] | None = None) -> dict[str, str]:
    """Sets OPENSSL_CONF and TF_TLS_GROUPS in `environ` (default: this process) when they are not set yet and the groups are not off. Call it before the first HTTPS call.
    An OPENSSL_CONF of the operator's own is respected. Returns what happened: {'state': 'applied'|'already'|'off'|'azure'|'own-config', 'groups': ..., 'openssl': ...}."""
    env = os.environ if environ is None else environ
    info = {"openssl": ssl.OPENSSL_VERSION, "groups": ""}
    if in_azure(env):
        return {**info, "state": "azure"}
    groups = configured_groups(env)
    if not groups:
        return {**info, "state": "off"}
    info["groups"] = groups
    current = env.get("OPENSSL_CONF", "")
    if current and Path(current).resolve() != CONFIG_PATH:
        return {**info, "state": "own-config"}
    if current and env.get("TF_TLS_GROUPS") == groups:
        return {**info, "state": "already"}
    env["OPENSSL_CONF"] = str(CONFIG_PATH)
    env["TF_TLS_GROUPS"] = groups
    env["TF_TLS_APPLIED"] = "1"
    return {**info, "state": "applied"}


def describe(environ: MutableMapping[str, str] | None = None) -> str:
    """One line for the console: Python / OpenSSL versions and the offered groups. No secret."""
    import platform

    info = apply(environ)
    return f"tls: python {platform.python_version()} {ssl.OPENSSL_VERSION}; key-exchange groups {info['groups'] or 'OpenSSL default'} ({info['state']})"
