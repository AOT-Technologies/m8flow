# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""CORS at the Connexion ASGI edge + served-object / entrypoint checks.

Preflight OPTIONS and Connexion-layer errors never reach Flask, so CORS must
live on Starlette CORSMiddleware (not flask_cors). These tests go through the
Connexion test client, which is the same ASGI stack uvicorn serves.
"""

from __future__ import annotations

import re
from pathlib import Path

from connexion import FlaskApp

from m8flow_backend.api_versions import API_VERSION_PREFIXES

_REPO_ROOT = Path(__file__).resolve().parents[5]
_FRONTEND_ORIGIN = "http://localhost:6841"
_DESIGNER_ORIGIN = "http://localhost:6853"
_VITE_ORIGIN = "http://localhost:5173"
_ALLOWED_HEADERS = ("authorization", "content-type", "accept", "x-m8flow-tenant-id", "x-m8flow-business-key")


def _preflight(client, path, *, origin, request_method="GET", request_headers="Authorization, Content-Type, Accept"):
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": request_method,
            "Access-Control-Request-Headers": request_headers,
        },
    )


def test_preflight_allows_local_ui_origins(client):
    for origin in (_FRONTEND_ORIGIN, _DESIGNER_ORIGIN, _VITE_ORIGIN):
        response = _preflight(client, "/v1.0/ping", origin=origin)
        assert response.status_code == 200, origin
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["access-control-allow-credentials"] == "true"
        allowed = {h.strip().lower() for h in response.headers["access-control-allow-headers"].split(",")}
        assert set(_ALLOWED_HEADERS) <= allowed
        assert response.headers["access-control-allow-origin"] != "*"


def test_preflight_rejects_unknown_origin(client):
    response = _preflight(client, "/v1.0/ping", origin="http://evil.example")
    assert response.status_code == 400
    assert response.headers.get("access-control-allow-origin") != "http://evil.example"


def test_preflight_covers_connexion_operation_path(client):
    response = _preflight(client, "/v1.0/m8flow/ping", origin=_FRONTEND_ORIGIN)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN


def test_connexion_error_response_includes_cors_headers(client):
    """Validation fails at the ASGI layer; CORS must still attach to that 400."""
    response = client.get(
        "/v1.0/m8flow/tenant-login-url",
        headers={"Origin": _FRONTEND_ORIGIN},
    )
    assert response.status_code == 400
    assert response.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"


def test_flask_liveness_response_includes_cors_headers(client):
    response = client.get("/v1.0/ping", headers={"Origin": _FRONTEND_ORIGIN})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN


def test_env_origin_is_additive(db_engine, monkeypatch):
    extra = "http://localhost:9999"
    monkeypatch.setenv("M8FLOW_BACKEND_CORS_ALLOW_ORIGINS", extra)
    from m8flow_backend.app import create_app

    application = create_app()
    raw = application.test_client(follow_redirects=False)
    response = raw.options(
        "/v1.0/ping",
        headers={
            "Origin": extra,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == extra

    still_default = raw.options(
        "/v1.0/ping",
        headers={
            "Origin": _FRONTEND_ORIGIN,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert still_default.status_code == 200
    assert still_default.headers["access-control-allow-origin"] == _FRONTEND_ORIGIN


def test_create_app_returns_connexion_asgi_flask_app(connexion_app):
    assert isinstance(connexion_app, FlaskApp)
    assert callable(connexion_app)


def test_entrypoint_serves_connexion_asgi_without_wsgi_interface():
    # Comments may mention the historical drop; uvicorn must not actually get the flag.
    for rel in (
        "m8flow-backend/bin/run_m8flow_backend.sh",
        "m8flow-backend/bin/run_m8flow_backend.ps1",
    ):
        text = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "m8flow_backend.app:app" in text
        assert not re.search(r"(?<!no )--interface\s+wsgi", text)


def test_served_host_paths_respond(client):
    assert client.get("/").status_code == 200
    for path in ("/v1.0/status", "/v1.0/ping", "/v1.0/healthy", "/v1.0/readyz"):
        assert client.get(path).status_code == 200, path

    ping = client.get("/v1.0/m8flow/ping")
    assert ping.status_code == 200
    assert ping.get_json().get("ok") is True or ping.get_json().get("status") == "ok"

    spec = client.get("/v1.0/m8flow/openapi.json")
    assert spec.status_code == 200
    body = spec.get_json()
    assert body.get("openapi") or body.get("swagger")

    ui = client.get("/v1.0/m8flow/ui")
    assert ui.status_code in {200, 307, 308}
    ui_slash = client.get("/v1.0/m8flow/ui/")
    assert ui_slash.status_code == 200
    assert "html" in (ui_slash.headers.get("content-type") or "").lower()


_FORM_ORIGIN = "https://forms.example.com"
# Same shape ExternalFormService.generate_reference_id() produces: 43 URL-safe chars.
_REFERENCE_ID = "test-ref_" + "A" * 34


def _is_public_cors(response) -> bool:
    return (
        response.headers.get("access-control-allow-origin") == "*"
        and "access-control-allow-credentials" not in response.headers
    )


def test_public_external_form_paths_allow_any_origin_without_credentials(client):
    """The external form page lives on a modeler-set host (e.g. formsflow), so its
    browser calls come from origins no static allowlist can know. The reference ID
    is the bearer secret; these paths never use cookies."""
    for prefix in API_VERSION_PREFIXES:
        for path, method in (
            (f"{prefix}/m8flow/external-forms/{_REFERENCE_ID}", "GET"),
            (f"{prefix}/m8flow/external-forms/{_REFERENCE_ID}/submit", "POST"),
        ):
            response = _preflight(
                client, path, origin=_FORM_ORIGIN, request_method=method, request_headers="Content-Type, X-Custom"
            )
            assert response.status_code == 200, path
            assert _is_public_cors(response), path

    actual = client.get(f"/v1.0/m8flow/external-forms/{_REFERENCE_ID}", headers={"Origin": _FORM_ORIGIN})
    assert _is_public_cors(actual)


def test_generated_reference_ids_match_the_public_cors_path():
    """The public CORS match is pinned to the reference ID format; changing the
    generator without updating it would silently break external form pages."""
    from m8flow_backend.app import _PUBLIC_ANY_ORIGIN_PATH
    from m8flow_backend.services.external_form_service import ExternalFormService

    for _ in range(200):
        reference_id = ExternalFormService.generate_reference_id()
        for prefix in API_VERSION_PREFIXES:
            assert _PUBLIC_ANY_ORIGIN_PATH.fullmatch(f"{prefix}/m8flow/external-forms/{reference_id}/submit")


def test_public_external_form_paths_allow_private_network_preflight(client):
    """A public form page calling a backend on a private address gets a Chrome
    private-network preflight; only the public external-form paths opt in."""
    headers = {
        "Origin": _FORM_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
        "Access-Control-Request-Private-Network": "true",
    }
    for prefix in API_VERSION_PREFIXES:
        response = client.options(f"{prefix}/m8flow/external-forms/{_REFERENCE_ID}/submit", headers=headers)
        assert response.status_code == 200, prefix
        assert response.headers["access-control-allow-private-network"] == "true"

    headers["Origin"] = _DESIGNER_ORIGIN
    response = client.options("/v1.0/m8flow/external-form-notifications", headers=headers)
    assert response.status_code == 400
    assert "access-control-allow-private-network" not in response.headers


def test_signed_in_work_item_submit_keeps_credentialed_cors(client):
    """/m8flow/external-forms/<work_item_id>/submit shares the public prefix but needs a
    signed-in user, so it keeps the allowlisted, credentialed policy."""
    for prefix in API_VERSION_PREFIXES:
        path = f"{prefix}/m8flow/external-forms/123/submit"
        allowed = _preflight(client, path, origin=_DESIGNER_ORIGIN, request_method="POST")
        assert allowed.status_code == 200, path
        assert allowed.headers["access-control-allow-origin"] == _DESIGNER_ORIGIN
        assert allowed.headers["access-control-allow-credentials"] == "true"

        foreign = _preflight(client, path, origin=_FORM_ORIGIN, request_method="POST")
        assert foreign.status_code == 400, path


def test_other_paths_under_the_external_form_prefix_keep_credentialed_cors(client):
    """Only the exact public shapes get any-origin CORS; malformed paths and any route
    added under the prefix later keep the allowlisted policy."""
    for prefix in API_VERSION_PREFIXES:
        base = f"{prefix}/m8flow/external-forms"
        for path in (
            f"{base}/{_REFERENCE_ID}/extra",
            f"{base}/{_REFERENCE_ID}/submit/extra",
            f"{base}//submit",
            f"{base}/status",
            f"{base}/{_REFERENCE_ID[:-1]}",
            f"{base}/{_REFERENCE_ID}x",
            f"{base}/{_REFERENCE_ID[:-1]}.",
            f"{base}/",
        ):
            response = _preflight(client, path, origin=_FORM_ORIGIN, request_method="POST")
            assert response.status_code == 400, path
            assert not _is_public_cors(response), path


def test_only_the_canonical_public_path_gets_any_origin_cors(client):
    """Percent-encoded separators or dot-segments, doubled slashes and trailing slashes
    never get any-origin CORS, even where the router would decode them to a public route."""
    for prefix in API_VERSION_PREFIXES:
        base = f"{prefix}/m8flow/external-forms"
        canonical = f"{base}/{_REFERENCE_ID}/submit"
        assert _is_public_cors(_preflight(client, canonical, origin=_FORM_ORIGIN, request_method="POST"))
        assert _is_public_cors(client.post(canonical, json={"data": {}}, headers={"Origin": _FORM_ORIGIN}))

        for path in (
            f"{base}/{_REFERENCE_ID}%2Fsubmit",
            f"{base}/{_REFERENCE_ID}%2fsubmit",
            f"{base}/{_REFERENCE_ID}%5Csubmit",
            f"{base}/{_REFERENCE_ID}%252Fsubmit",
            f"{base}/%2e%2e/{_REFERENCE_ID}/submit",
            f"{base}/%2E%2E/{_REFERENCE_ID}/submit",
            f"{base}/{_REFERENCE_ID}/%2e%2e/123/submit",
            f"{base}/{_REFERENCE_ID[:-1]}%41/submit",
            f"/{base}/{_REFERENCE_ID}/submit",
            f"{base}/{_REFERENCE_ID}/submit/",
            f"{base}//{_REFERENCE_ID}/submit",
        ):
            preflight = _preflight(client, path, origin=_FORM_ORIGIN, request_method="POST")
            assert preflight.status_code == 400, path
            assert not _is_public_cors(preflight), path
            actual = client.post(path, json={"data": {}}, headers={"Origin": _FORM_ORIGIN})
            assert not _is_public_cors(actual), path


def test_unknown_origin_still_rejected_off_external_form_paths(client):
    response = _preflight(client, "/v1.0/m8flow/external-form-notifications", origin=_FORM_ORIGIN)
    assert response.status_code == 400
