# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Keycloak organization-group name ↔ neutral tenant role.

Token verification uses this mapping for RBAC roles. The membership adapter
also preserves normalized directory-group names separately because workflow
lanes may intentionally use names such as ``Submitters``.
"""
from __future__ import annotations

from types import MappingProxyType

from m8flow_backend.integrations.auth.base.roles import (
    VALID_TENANT_ROLE_NAMES,
    normalize_tenant_role_name,
    normalize_tenant_role_names,
)

# Neutral role-name validation lives in ``base.roles``; re-exported here so the
# existing Keycloak-side importer (groups) is unchanged.
__all__ = [
    "ORGANIZATION_GROUP_FOR_TENANT_ROLE",
    "ORGANIZATION_GROUP_ROLE_MAPPING_CONFIGURED_ATTRIBUTE",
    "ORGANIZATION_GROUP_ROLE_NAMES_ATTRIBUTE",
    "TENANT_ROLE_FOR_ORGANIZATION_GROUP",
    "normalize_tenant_role_name",
    "normalize_tenant_role_names",
    "organization_group_name_candidates_for_tenant_role",
    "primary_organization_group_name_for_tenant_role",
    "tenant_roles_for_organization_group",
]

ORGANIZATION_GROUP_FOR_TENANT_ROLE = MappingProxyType(
    {
        "tenant-admin": "Administrators",
        "editor": "Designers",
        "integrator": "Support",
        "reviewer": "Approvers",
        "task-reassign": "Task Reassigners",
        "submitter": "Submitters",
        "viewer": "Viewers",
    }
)

TENANT_ROLE_FOR_ORGANIZATION_GROUP = MappingProxyType(
    {group: role for role, group in ORGANIZATION_GROUP_FOR_TENANT_ROLE.items()}
)

ORGANIZATION_GROUP_ROLE_NAMES_ATTRIBUTE = "m8flow_role_names"
ORGANIZATION_GROUP_ROLE_MAPPING_CONFIGURED_ATTRIBUTE = "m8flow_role_mapping_configured"


def organization_group_name_candidates_for_tenant_role(role_name: str | None) -> tuple[str, ...]:
    normalized = normalize_tenant_role_name(role_name)
    if not normalized:
        return ()
    candidates: list[str] = []
    mapped = ORGANIZATION_GROUP_FOR_TENANT_ROLE.get(normalized)
    if mapped:
        candidates.append(mapped)
    if normalized not in candidates:
        candidates.append(normalized)
    return tuple(candidates)


def primary_organization_group_name_for_tenant_role(role_name: str | None) -> str:
    candidates = organization_group_name_candidates_for_tenant_role(role_name)
    return candidates[0] if candidates else ""


def tenant_roles_for_organization_group(group_name: str | None) -> tuple[str, ...]:
    normalized = str(group_name or "").strip().strip("/")
    if not normalized:
        return ()
    if "/" in normalized:
        normalized = normalized.split("/")[-1].strip()
    mapped = TENANT_ROLE_FOR_ORGANIZATION_GROUP.get(normalized)
    if mapped:
        return (mapped,)
    if normalized in VALID_TENANT_ROLE_NAMES:
        return (normalized,)
    return ()
