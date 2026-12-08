# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the MCP tools controller.

Covers the three thin Connexion operation functions over
services.mcp_catalog_service -- catalog listing, connection ping, and tool
execution -- including the bearer-token forwarding and the error/status-code
mapping contract each documents. Mirrors test_connectors_controller.py's
Flask-app-context + patch pattern; services.mcp_catalog_service's functions are
async, so they are patched with AsyncMock and driven through the controller's
own _run_coroutine bridge exactly as a real request would.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest

from flask import Flask, g

from m8flow_backend.routes import mcp_tools_controller


@contextmanager
def _request_context(headers=None, token=None):
    """``token`` stands in for ``g.token``, which the auth middleware sets to the exact
    token it authenticated the request with."""
    app = Flask(__name__)
    with app.test_request_context("/m8flow/mcp-tools", headers=headers or {}):
        if token is not None:
            g.token = token
        yield


@pytest.fixture(autouse=True)
def open_gate(monkeypatch):
    """The YAML gate is covered end to end in test_mcp_tools_permissions.py; these tests
    exercise token forwarding and status mapping."""
    monkeypatch.setattr("m8flow_backend.authorization.decorators.require_current_user", lambda: object())
    monkeypatch.setattr("m8flow_backend.authorization.decorators.allow_uri", lambda *_a, **_k: True)


def test_list_mcp_tools_catalog_returns_catalog_on_success():
    catalog = {
        "server_url": "https://mcp.example",
        "protocol_version": "2024-11-05",
        "tool_count": 1,
        "tools": [{"name": "ping_tool", "badge": "read"}],
    }
    with _request_context(token="abc123"), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "get_catalog",
        AsyncMock(return_value=catalog),
    ) as mock_get_catalog:
        response = mcp_tools_controller.list_mcp_tools_catalog()

    assert response.status_code == 200
    assert json.loads(response.get_data(as_text=True)) == catalog
    mock_get_catalog.assert_awaited_once_with("abc123")


def test_list_mcp_tools_catalog_maps_error_dict_to_502():
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "get_catalog",
        AsyncMock(return_value={"error": "Could not connect to the MCP server: boom"}),
    ):
        response = mcp_tools_controller.list_mcp_tools_catalog()

    assert response.status_code == 502
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "mcp_catalog_unavailable"
    assert "boom" in body["message"]


def test_list_mcp_tools_catalog_passes_through_a_service_provided_status_code():
    """get_catalog's one explicit status_code (503) must be forwarded, not
    flattened to the 502 default."""
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "get_catalog",
        AsyncMock(
            return_value={
                "error": "M8FLOW_MCP_SERVER_URL is not configured.",
                "status_code": 503,
            }
        ),
    ):
        response = mcp_tools_controller.list_mcp_tools_catalog()

    assert response.status_code == 503
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "mcp_catalog_unavailable"


def test_list_mcp_tools_catalog_forwards_empty_token_when_unauthenticated():
    """No authenticated token -> "" forwarded, never None (service does
    `token.strip() if isinstance(token, str) else ""`, so a raw string is the
    contract even when no token was authenticated)."""
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "get_catalog",
        AsyncMock(return_value={"tools": [], "tool_count": 0}),
    ) as mock_get_catalog:
        mcp_tools_controller.list_mcp_tools_catalog()

    mock_get_catalog.assert_awaited_once_with("")


def test_check_mcp_connection_always_returns_200_regardless_of_ok_or_authorized():
    ping_result = {"ok": False, "latency_ms": 12, "protocol_version": None, "authorized": False}
    with _request_context(token="xyz"), patch.object(
        mcp_tools_controller.mcp_catalog_service, "ping", AsyncMock(return_value=ping_result)
    ) as mock_ping:
        response = mcp_tools_controller.check_mcp_connection()

    assert response.status_code == 200
    assert json.loads(response.get_data(as_text=True)) == ping_result
    mock_ping.assert_awaited_once_with("xyz")


def test_execute_mcp_tool_passes_body_fields_through_and_returns_result():
    with _request_context(token="abc123"), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(return_value={"result": "done"}),
    ) as mock_execute:
        response = mcp_tools_controller.execute_mcp_tool(
            {"tool_name": "some_tool", "arguments": {"x": 1}, "confirm": True}
        )

    assert response.status_code == 200
    assert json.loads(response.get_data(as_text=True)) == {"result": "done"}
    mock_execute.assert_awaited_once_with("abc123", "some_tool", {"x": 1}, True)


def test_execute_mcp_tool_defaults_arguments_to_empty_dict_and_confirm_to_false():
    with _request_context(token="abc123"), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(return_value={"result": "ok"}),
    ) as mock_execute:
        mcp_tools_controller.execute_mcp_tool({"tool_name": "some_tool"})

    mock_execute.assert_awaited_once_with("abc123", "some_tool", {}, False)


def test_execute_mcp_tool_maps_service_status_code_400_through():
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(
            return_value={
                "error": "confirmation_required",
                "message": "This tool performs a write operation and requires confirm=true to execute.",
                "status_code": 400,
            }
        ),
    ):
        response = mcp_tools_controller.execute_mcp_tool({"tool_name": "writer_tool"})

    assert response.status_code == 400
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "confirmation_required"


def test_execute_mcp_tool_maps_upstream_auth_rejection_through_as_502():
    """An auth rejection by the MCP server reaches this controller as a 502.

    The service normalizes the upstream 401/403 itself (see
    ``mcp_catalog_service.execute_tool``) precisely so this endpoint never answers
    a POST with 401 -- the frontend's HttpService would read that as an expired
    session and redirect the admin to login. The controller just passes the
    service's status through; the reason survives in the message.
    """
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(
            return_value={
                "error": "mcp_call_failed",
                "message": "Not authorized to reach the MCP server (HTTP 403).",
                "status_code": 502,
            }
        ),
    ):
        response = mcp_tools_controller.execute_mcp_tool({"tool_name": "dangerous_tool"})

    assert response.status_code == 502
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "mcp_call_failed"
    assert "HTTP 403" in body["message"]


def test_execute_mcp_tool_defaults_to_400_when_service_omits_status_code():
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(return_value={"error": "unexpected_shape", "message": "no status_code key"}),
    ):
        response = mcp_tools_controller.execute_mcp_tool({"tool_name": "some_tool"})

    assert response.status_code == 400


def test_execute_mcp_tool_returns_400_not_500_when_body_is_none():
    """A malformed/empty JSON body can reach here as None; dereferencing
    `.get` on it must not 500."""
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(side_effect=AssertionError("the service must never be called for an invalid body")),
    ) as mock_execute:
        response = mcp_tools_controller.execute_mcp_tool(None)

    assert response.status_code == 400
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "invalid_request_body"
    mock_execute.assert_not_awaited()


def test_execute_mcp_tool_returns_400_not_500_when_body_is_not_a_dict():
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(side_effect=AssertionError("the service must never be called for an invalid body")),
    ) as mock_execute:
        response = mcp_tools_controller.execute_mcp_tool("not-a-dict")

    assert response.status_code == 400
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "invalid_request_body"
    mock_execute.assert_not_awaited()


def test_execute_mcp_tool_returns_400_when_arguments_is_not_a_dict():
    """A non-dict arguments value would otherwise reach the service and fail
    there as an opaque 502 instead of an immediate 400."""
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(side_effect=AssertionError("the service must never be called for invalid arguments")),
    ) as mock_execute:
        response = mcp_tools_controller.execute_mcp_tool(
            {"tool_name": "some_tool", "arguments": ["not", "a", "dict"]}
        )

    assert response.status_code == 400
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "invalid_request_body"
    mock_execute.assert_not_awaited()


def test_execute_mcp_tool_returns_400_when_tool_name_is_missing():
    with _request_context(), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "execute_tool",
        AsyncMock(side_effect=AssertionError("the service must never be called for a missing tool_name")),
    ) as mock_execute:
        response = mcp_tools_controller.execute_mcp_tool({"arguments": {}})

    assert response.status_code == 400
    body = json.loads(response.get_data(as_text=True))
    assert body["error_code"] == "invalid_request_body"
    mock_execute.assert_not_awaited()


def test_execute_mcp_tool_returns_400_when_tool_name_is_blank_or_whitespace():
    for blank_tool_name in ["", "   "]:
        with _request_context(), patch.object(
            mcp_tools_controller.mcp_catalog_service,
            "execute_tool",
            AsyncMock(side_effect=AssertionError("the service must never be called for a blank tool_name")),
        ) as mock_execute:
            response = mcp_tools_controller.execute_mcp_tool({"tool_name": blank_tool_name})

        assert response.status_code == 400, blank_tool_name
        body = json.loads(response.get_data(as_text=True))
        assert body["error_code"] == "invalid_request_body"
        mock_execute.assert_not_awaited()


def test_execute_mcp_tool_returns_400_when_tool_name_is_not_a_string():
    for non_string_tool_name in [123, ["list_reports"], {"name": "list_reports"}]:
        with _request_context(), patch.object(
            mcp_tools_controller.mcp_catalog_service,
            "execute_tool",
            AsyncMock(
                side_effect=AssertionError("the service must never be called for a non-string tool_name")
            ),
        ) as mock_execute:
            response = mcp_tools_controller.execute_mcp_tool({"tool_name": non_string_tool_name})

        assert response.status_code == 400, non_string_tool_name
        body = json.loads(response.get_data(as_text=True))
        assert body["error_code"] == "invalid_request_body"
        mock_execute.assert_not_awaited()


def test_run_coroutine_runs_the_coroutine_when_no_loop_is_running():
    """The normal Flask WSGI path: no running loop, so asyncio.run drives it."""

    async def _answer():
        return 42

    assert mcp_tools_controller._run_coroutine(_answer()) == 42


def test_run_coroutine_refuses_promptly_inside_a_running_loop():
    """Sync-only contract: refuse rather than block the caller's event loop.

    The old implementation offloaded to a ThreadPoolExecutor and blocked on
    ``.result()``, stalling the running loop for a whole MCP round-trip. Called
    directly on the loop thread it would therefore sit here for the coroutine's
    full duration; the elapsed-time bound is the "does not block indefinitely"
    half of the guard and the ``RuntimeError`` is the "fails loudly" half.
    """
    slept = False

    async def _slow():
        nonlocal slept
        await asyncio.sleep(30)
        slept = True

    async def _drive():
        # A plain sync call from the loop thread -- exactly how a Connexion
        # view would reach _run_coroutine if the stack ever went async.
        started_at = time.monotonic()
        with pytest.raises(RuntimeError, match="sync-only"):
            mcp_tools_controller._run_coroutine(_slow())
        return time.monotonic() - started_at

    elapsed = asyncio.run(_drive())
    assert elapsed < 5, f"_run_coroutine blocked the running loop for {elapsed:.1f}s"
    assert slept is False


def test_forwards_the_authenticated_token_never_a_header_the_middleware_ignored():
    """The middleware authenticates with the cookie when the header is not an exact
    "Bearer <token>" (e.g. a lowercase scheme). Forwarding that ignored header would let
    the backend authorize one identity while the MCP call runs as another."""
    headers = {"Authorization": "bearer someone-elses-token", "Cookie": "access_token=cookie-tok"}
    with _request_context(headers, token="cookie-tok"), patch.object(
        mcp_tools_controller.mcp_catalog_service,
        "get_catalog",
        new=AsyncMock(return_value={"server_url": "u", "protocol_version": "p", "tool_count": 0, "tools": []}),
    ) as get_catalog:
        response = mcp_tools_controller.list_mcp_tools_catalog()
    assert response.status_code == 200
    get_catalog.assert_awaited_once_with("cookie-tok")


def test_execute_mcp_tool_returns_400_when_confirm_is_not_a_boolean():
    """The write gate needs confirm to be exactly true; a string or number is a malformed
    body (invalid_request_body), not a missing confirmation (confirmation_required)."""
    for bad_confirm in ["true", 1, "yes", None]:
        with _request_context(token="abc123"), patch.object(
            mcp_tools_controller.mcp_catalog_service,
            "execute_tool",
            AsyncMock(side_effect=AssertionError("the service must never be called for a non-boolean confirm")),
        ) as mock_execute:
            response = mcp_tools_controller.execute_mcp_tool({"tool_name": "some_tool", "confirm": bad_confirm})

        assert response.status_code == 400, bad_confirm
        body = json.loads(response.get_data(as_text=True))
        assert body["error_code"] == "invalid_request_body", bad_confirm
        mock_execute.assert_not_awaited()
