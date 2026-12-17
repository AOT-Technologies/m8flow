# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Context management utilities for storing request-scoped data."""

from __future__ import annotations

import logging
from contextvars import ContextVar

# Plain stdlib logger: importing src.utils.logging here would form an import cycle with it.
logger = logging.getLogger(__name__)

# Context variables for storing request-scoped data
AUTH_TOKEN_KEY = "auth_token"
TENANT_ID_KEY = "tenant_id"
COMPANY_ID_KEY = "company_id"  # For compatibility

_auth_token_var: ContextVar[str | None] = ContextVar(AUTH_TOKEN_KEY, default=None)
_tenant_id_var: ContextVar[str | None] = ContextVar(TENANT_ID_KEY, default=None)
_company_id_var: ContextVar[str | None] = ContextVar(COMPANY_ID_KEY, default=None)
# Per-request tenant-scoped ("finalized") token set by TenantContextMiddleware. When present it is
# forwarded to the backend instead of the broad shared-realm session token, so tenant + RBAC resolve
# exactly like a finalized web session.
_finalized_token_var: ContextVar[str | None] = ContextVar("finalized_token", default=None)


def _oidc_session_token() -> str | None:
    """Return the per-user access token from an active OIDCProxy session, if any.

    In remote/HTTP mode the browser login flow makes the user's token available
    via FastMCP's request-scoped dependency. Outside a request (e.g. stdio mode)
    this quietly returns ``None`` so the other resolution strategies apply.
    """
    try:
        from fastmcp.server.dependencies import get_access_token

        access = get_access_token()
        token = getattr(access, "token", None) if access is not None else None
        return token or None
    except Exception:
        return None


def _forwarded_bearer_token() -> str | None:
    """Return the bearer token sent on the *current HTTP request*, if there is one.

    This is the token an MCP client puts in the request's ``Authorization`` header.
    It is how the m8flow-backend catalog bridge authenticates: it opens a short-lived
    MCP session per call and forwards the CALLING USER'S OWN token as
    ``Authorization: Bearer <token>`` (see
    ``m8flow_backend/services/mcp_catalog_service.py``), so tools run with exactly
    that user's tenant + RBAC rather than a shared service identity.

    Read via ``get_http_request()`` (the raw Starlette request, whose headers are
    unfiltered) with ``get_http_headers(include={"authorization"})`` as a fallback --
    FastMCP strips ``authorization`` from ``get_http_headers()`` by default, so it has
    to be opted back in explicitly there. Two paths because ``pyproject.toml`` pins
    only ``fastmcp>=0.3.0``: neither accessor is guaranteed across that whole range,
    and a version that supports either one still works.

    This is deliberately NOT an authentication bypass:

    * When an auth provider is configured (OIDCProxy), FastMCP's auth middleware
      verifies the request before any tool body runs, so a forged header never
      reaches this code -- and :func:`_oidc_session_token` outranks it regardless.
    * With no auth provider this server is a pass-through: the token is forwarded
      verbatim to the m8flow backend, which verifies its signature/expiry and applies
      its own RBAC and tenant scoping. A forged or expired token therefore earns a
      backend 401, never elevated access. That is the same trust model the static
      ``M8FLOW_BEARER_TOKEN`` strategy already relies on.

    Returns:
        The raw credential (no ``"Bearer "`` prefix), or None outside an HTTP request
        (e.g. stdio mode) and for anything that is not a non-empty bearer credential.
    """
    header = ""
    try:
        from fastmcp.server.dependencies import get_http_request

        header = get_http_request().headers.get("authorization") or ""
    except Exception:
        # No active HTTP request (stdio mode), or this fastmcp has no such accessor.
        try:
            from fastmcp.server.dependencies import get_http_headers

            header = get_http_headers(include={"authorization"}).get("authorization", "")
        except Exception:
            return None

    scheme, _, credentials = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return credentials.strip() or None


def get_session_token() -> str | None:
    """Resolve the shared-realm session token identifying the authenticated user.

    Resolution order:
      1. OIDCProxy per-user session token (remote/browser login).
      2. The bearer token forwarded on the current HTTP request.
      3. Explicit bearer token set at startup (env / settings).
      4. ROPC token auto-fetched (and refreshed) from Keycloak using
         KEYCLOAK_USERNAME / KEYCLOAK_PASSWORD.

    The per-request token (2) deliberately outranks the process-wide service
    identities (3) and (4): when a caller presents their own token, serving their
    request under a shared service account would hand them that account's tenant and
    permissions instead of their own, breaking tenant isolation.

    This is the *identity* token (used to look up / refresh the tenant selection). Tools
    should call :func:`get_auth_token`, which prefers the finalized tenant-scoped token.

    Returns:
        A usable access token, or None if none can be resolved.
    """
    # 1. Per-user token from a browser (OIDCProxy) session.
    session_token = _oidc_session_token()
    if session_token:
        return session_token

    # 2. Per-request token forwarded by this caller (e.g. the backend catalog bridge).
    forwarded_token = _forwarded_bearer_token()
    if forwarded_token:
        return forwarded_token

    # 3. Explicit bearer token captured at startup.
    static_token = _auth_token_var.get()
    if static_token:
        return static_token

    # 4. ROPC auto-login (lazy import avoids an import cycle at module load).
    from src.config import settings

    if settings.has_ropc_credentials:
        try:
            from src.auth.token_service import token_service

            return token_service.get_token_sync()
        except RuntimeError as exc:
            logger.warning("ROPC login failed: %s", exc)

    return None


def get_auth_token() -> str | None:
    """Return the token to forward to the m8flow backend for the current request.

    Prefers the finalized, tenant-scoped token set by ``TenantContextMiddleware`` (so the
    backend resolves tenant + RBAC like a finalized web session); falls back to the raw
    session token for single-tenant / service identities.
    """
    return _finalized_token_var.get() or get_session_token()


def set_finalized_token(token: str | None) -> None:
    """Set (or clear) the tenant-scoped token forwarded to the backend this request."""
    _finalized_token_var.set(token)


def set_auth_token(token: str) -> None:
    """Set authentication token in context.

    Args:
        token: Authentication token to set.
    """
    _auth_token_var.set(token)


def get_tenant_id() -> str | None:
    """Get tenant ID from context.

    Returns:
        Tenant ID or None if not set.
    """
    return _tenant_id_var.get()


def set_tenant_id(tenant_id: str) -> None:
    """Set tenant ID in context.

    Args:
        tenant_id: Tenant ID to set.
    """
    _tenant_id_var.set(tenant_id)


def get_company_id_safe() -> str | None:
    """Get company ID from context (alias for tenant_id for compatibility).

    Returns:
        Company/Tenant ID or None if not set.
    """
    return _company_id_var.get() or get_tenant_id()


def set_company_id(company_id: str) -> None:
    """Set company ID in context.

    Args:
        company_id: Company ID to set.
    """
    _company_id_var.set(company_id)


def clear_context() -> None:
    """Clear all context variables."""
    _auth_token_var.set(None)
    _tenant_id_var.set(None)
    _company_id_var.set(None)
    _finalized_token_var.set(None)
