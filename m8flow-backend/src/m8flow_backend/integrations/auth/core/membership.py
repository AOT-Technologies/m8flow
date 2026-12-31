# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Membership authority: the single place that decides whether a token's
membership for the active tenant can be used as-is, or must be enriched from
the provider's directory (AGENTS.md: "a token listing organizations is not
authoritative for RBAC").

Moved verbatim from ``m8flow_backend.auth.resolve`` (authProvider-analysis
redesign) so the rule lives with the auth seam, next to the providers whose
token shapes it depends on. ``auth.resolve`` re-exports every name, and its
``select(...)`` keeps composing them unchanged.

Pure: no Flask, no DB, no HTTP. ``Directory`` and ``TenantRepo`` are injected.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from typing import Protocol

from m8flow_backend.integrations.auth.base.errors import CapabilityNotSupported
from m8flow_backend.integrations.auth.base.models import Membership, TenantRef

logger = logging.getLogger(__name__)


class Directory(Protocol):
    """Membership lookup for a user (the thin-token enrichment source). Must
    *raise* on failure -- ``enrich_active_membership`` owns the fallback."""

    def list_memberships(self, *, username: str) -> list[Membership]:
        raise NotImplementedError


class TenantRepo(Protocol):
    """DB-backed tenant-identifier canonicalization (host-supplied)."""

    def canonical_tenant_id(self, *identifiers: str | None) -> str | None:
        raise NotImplementedError

    def current_identifiers(self, tenant_id: str) -> set[str]:
        raise NotImplementedError

    def slug_for_identifier(self, tenant_identifier: str) -> str | None:
        raise NotImplementedError


def _ref_tokens(membership: Membership) -> set[str]:
    tokens: set[str] = set()
    for value in (membership.tenant_ref.id, membership.tenant_ref.alias, membership.tenant_ref.name):
        if isinstance(value, str) and value.strip():
            tokens.add(value.strip())
    return tokens


def membership_for_active_tenant(
    memberships: list[Membership],
    tenant_id: str,
    *,
    tenant_repo: TenantRepo,
) -> Membership | None:
    """Match one membership to the active tenant by id, alias, name, or
    canonical row -- exact identifier match wins over a canonical-id match."""
    wanted = {tenant_id.strip()} if tenant_id.strip() else set()
    cookie_canonical = tenant_repo.canonical_tenant_id(tenant_id)
    if cookie_canonical:
        wanted.add(cookie_canonical)
    if not wanted:
        return None

    exact: list[Membership] = []
    canonical_hits: list[Membership] = []
    for membership in memberships:
        tokens = _ref_tokens(membership)
        if tokens & wanted:
            exact.append(membership)
            continue
        # Only the membership's own identifiers: adding tenant_id would match an
        # organization without a tenant row to whichever tenant was asked for.
        member_canonical = tenant_repo.canonical_tenant_id(*tokens)
        if member_canonical and member_canonical in wanted:
            canonical_hits.append(membership)
    if exact:
        return exact[0]
    if canonical_hits:
        return canonical_hits[0]
    return None


def active_membership_needs_enrichment(
    memberships: list[Membership],
    membership: Membership | None,
    *,
    require_lane_groups: bool = False,
) -> bool:
    """True when the active membership needs directory group enrichment.

    By default, retain the original auth behavior: a membership with either
    roles or groups is usable without a directory lookup. Lane assignment is
    the one path that needs the stronger rule because role claims alone do not
    identify BPMN lane groups. Callers on that path opt in with
    ``require_lane_groups=True``.

    A membership whose issuer asserted ``roles_complete`` *and* that carries
    groups whenever lanes are required is authoritative as-is. Groups alone are
    not: an old token still lists the groups its user has left.
    """
    if not memberships:
        return False
    if membership is None:
        return True
    if require_lane_groups:
        return not (membership.roles_complete and membership.groups)
    if membership.roles_complete:
        return False
    return not membership.roles and not membership.groups


def enrich_active_membership(
    *,
    username: str | None,
    tenant_id: str,
    membership: Membership | None,
    directory: Directory,
    tenant_repo: TenantRepo,
    directory_knows_user: bool = True,
) -> Membership | None:
    """Consult the directory for the active org's real groups when the token
    was thin.

    A directory that answers without listing the tenant means the user has left
    it: the result is then an empty, complete membership. A failure proves
    nothing, so the token's roles are kept, but not its lane groups: an old token
    still lists the ones its user has left.

    Pass ``directory_knows_user=False`` for an account from another realm. The
    directory is searched by username, so it may answer for somebody else: it is
    not asked about a tenant the token doesn't name, the token is kept whenever
    the tenant isn't found, and an answer never counts as complete, so it can't
    remove this user's lanes.
    """
    if membership is None and not directory_knows_user:
        return None
    if not isinstance(username, str) or not username.strip():
        return membership
    try:
        directory_memberships = directory.list_memberships(username=username.strip())
    except CapabilityNotSupported:
        return membership  # No directory to ask: the token is all there is.
    except Exception:
        logger.warning("Directory membership enrichment failed for user %s", username, exc_info=True)
        if membership is None or not directory_knows_user:
            return membership
        # A group can also name a role, so keep the names, only not as lanes.
        return replace(membership, roles=[*membership.roles, *membership.groups], groups=[])
    found = membership_for_active_tenant(directory_memberships, tenant_id, tenant_repo=tenant_repo)
    if not directory_knows_user:
        return replace(found, roles_complete=False) if found else membership
    if found is not None:
        return found
    tenant_ref = TenantRef(id=tenant_id) if membership is None else membership.tenant_ref
    return Membership(tenant_ref=tenant_ref, roles_complete=True, left=True)
