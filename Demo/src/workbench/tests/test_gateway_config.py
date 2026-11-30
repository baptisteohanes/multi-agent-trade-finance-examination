"""The outer app: security headers and the strict CSP on every response, same-origin only, the static SPA and ``/config.json`` outside the authenticated API, path containment."""

from __future__ import annotations

import pytest

import support
from tfdemo_common.config import ConfigError
from workbench_api import roles as R
from workbench_api.config import WorkbenchConfig
from workbench_api.gateway import CSP


def test_csp_forbids_inline_code_remote_code_and_framing():
    directives = {d.split()[0]: d.split()[1:] for d in CSP.split("; ")}
    assert directives["default-src"] == ["'self'"] and directives["script-src"] == ["'self'"] and directives["style-src"] == ["'self'"]
    assert "'unsafe-inline'" not in CSP and "'unsafe-eval'" not in CSP and "*" not in CSP.replace("'self'", "")
    assert directives["object-src"] == ["'none'"] and directives["base-uri"] == ["'none'"] and directives["frame-ancestors"] == ["'none'"] and directives["form-action"] == ["'self'"]
    assert directives["connect-src"] == ["'self'", "https://login.microsoftonline.com"] and directives["img-src"] == ["'self'", "blob:", "data:"]


@pytest.mark.parametrize("method,path,headers", [
    ("GET", "/healthz", {}), ("GET", "/", {}), ("GET", "/assets/app-abc123.js", {}), ("GET", "/config.json", {}), ("GET", "/missing", {}), ("GET", "/api/me", {}), ("GET", "/api/nothing", {}),
    ("POST", "/api/me", {}), ("POST", "/", {}),
])
def test_every_response_carries_the_security_headers(env, method, path, headers):
    response = env.client.request(method, path, headers=headers)
    assert response.headers["content-security-policy"].startswith("default-src 'self'")
    assert response.headers["x-content-type-options"] == "nosniff" and response.headers["x-frame-options"] == "DENY" and response.headers["referrer-policy"] == "no-referrer"
    assert "cache-control" in response.headers and not any(h.lower().startswith("access-control-") for h in response.headers)


def test_authenticated_api_answers_are_never_cached(env):
    response = env.client.get("/api/me", headers=support.bearer(env.tokens.user(R.EXAMINER)))
    assert response.headers["cache-control"] == "no-store"


def test_the_spa_is_served_without_a_token_and_the_hashed_assets_are_immutable(env):
    index = env.client.get("/")
    assert index.status_code == 200 and "<title>workbench</title>" in index.text and index.headers["cache-control"] == "no-cache" and index.headers["content-type"].startswith("text/html")
    asset = env.client.get("/assets/app-abc123.js")
    assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"] and asset.headers["content-type"].startswith("text/javascript")
    assert env.client.head("/").status_code == 200 and env.client.head("/").content == b""


def test_config_json_has_the_public_sign_in_values_only(env):
    body = env.client.get("/config.json").json()
    assert body == {"tenantId": support.TENANT, "clientId": support.CLIENT_ID, "authority": f"https://login.microsoftonline.com/{support.TENANT}", "scope": "api://tf-workbench-demo/access_as_user"}
    assert env.client.post("/config.json").status_code == 405


@pytest.mark.parametrize("path", ["/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "//etc/passwd", "/assets//app-abc123.js", "/assets\\..\\secret.txt", "/secret.txt", "/assets/", "/api/index.html",
                                  "/api", "/index.html/", "/.env", "/assets/%00.js"])
def test_nothing_outside_the_build_folder_is_served(env, path):
    response = env.client.get(path)
    assert response.status_code in (404, 403, 401, 307), path
    assert "must never be served" not in response.text


def test_api_paths_never_fall_through_to_the_static_handler(env):
    (env.static / "api").mkdir()
    (env.static / "api" / "me").write_text("static file", encoding="utf-8")
    assert env.client.get("/api/me").status_code == 401                 # the API answers (and denies) it; the file is never read
    assert env.client.get("/api/me", headers=support.bearer(env.tokens.user(R.EXAMINER))).json()["roles"] == [R.EXAMINER]


def test_non_get_methods_on_static_paths_are_refused(env):
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert env.client.request(method, "/").status_code == 405


def test_missing_build_is_a_404_not_an_error(env, tmp_path):
    for p in env.static.rglob("*"):
        if p.is_file():
            p.unlink()
    assert env.client.get("/").status_code == 404


# ---------------------------------------------------------------------- configuration
BASE = {"TF_TENANT_ID": support.TENANT, "TF_WORKBENCH_AUDIENCES": f"{support.CLIENT_ID},{support.APP_URI}"}


def test_config_derives_the_sign_in_values_from_the_audience_set():
    cfg = WorkbenchConfig.from_env({**BASE, "TF_WORKBENCH_STATIC_DIR": "/srv/web"})
    assert cfg.client_id == support.CLIENT_ID and cfg.app_id_uri == support.APP_URI and cfg.scope == "api://tf-workbench-demo/access_as_user" and str(cfg.static_dir).replace("\\", "/") == "/srv/web"
    assert cfg.max_upload_bytes == 20 * 1024 * 1024


def test_config_scope_override_and_client_id_only_audience():
    cfg = WorkbenchConfig.from_env({"TF_TENANT_ID": support.TENANT, "TF_WORKBENCH_AUDIENCES": support.CLIENT_ID, "TF_WORKBENCH_SCOPE": "api://custom/access_as_user", "TF_UPLOAD_MAX_BYTES": "1024"})
    assert cfg.scope == "api://custom/access_as_user" and cfg.max_upload_bytes == 1024
    assert WorkbenchConfig.from_env({"TF_TENANT_ID": support.TENANT, "TF_WORKBENCH_AUDIENCES": support.CLIENT_ID}).scope == f"api://{support.CLIENT_ID}/access_as_user"


@pytest.mark.parametrize("env_", [{}, {"TF_TENANT_ID": support.TENANT}, {"TF_TENANT_ID": "not-a-guid", "TF_WORKBENCH_AUDIENCES": support.CLIENT_ID}, {"TF_TENANT_ID": support.TENANT, "TF_WORKBENCH_AUDIENCES": support.APP_URI}])
def test_config_fails_closed(env_):
    with pytest.raises(ConfigError):
        WorkbenchConfig.from_env(env_)
