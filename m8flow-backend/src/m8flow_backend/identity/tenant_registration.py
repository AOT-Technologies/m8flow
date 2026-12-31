# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Register a tenant whose Keycloak organization is owned by another system.

Never creates, changes or deletes the organization itself.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from m8flow_backend.errors import ApiError
from m8flow_backend.integrations.auth import get_auth_provider
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, TenantNotFound
from m8flow_backend.integrations.auth.base.models import TenantRef
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus
from m8flow_backend.secrets.provisioning import (
    TenantVaultProvisioningError,
    provision_vault_identity_if_enabled,
)
from m8flow_backend.services.tenant_service import TenantService

LOGGER = logging.getLogger(__name__)

# Slugs qualify group names ("slug:role") and appear in URL paths.
_SLUG_RE = re.compile(r"[^\s/:\x00-\x1f\x7f]{1,255}")
_LOCK_KEY = int.from_bytes(sha256(b"m8flow:tenant-registration").digest()[:8], "big", signed=True)


@dataclass(frozen=True)
class TenantRegistration:
    tenant: M8flowTenantModel
    created: bool
    organization_found: bool


def register_tenant(
    session: Session, *, tenant_id: str, slug: str, name: str, registered_by: str
) -> TenantRegistration:
    """Save the tenant and commit, or raise ``ApiError`` with nothing saved. Safe to repeat."""
    tenant_id, slug, name = _validated(tenant_id, slug, name)
    try:
        organization_found = _organization_found(tenant_id, slug)
        for last_attempt in (False, True):
            try:
                tenant, created = _save(session, tenant_id, slug, name, registered_by)
                # Every time: a placeholder or an earlier partial attempt may lack these.
                provision_vault_identity_if_enabled(tenant_id)
                if organization_found:
                    get_auth_provider().directory_admin.ensure_default_groups(
                        TenantRef(id=tenant_id, alias=slug)
                    )
                # Not left to request teardown, where a failed commit would follow a 201.
                session.commit()
                return TenantRegistration(tenant, created, organization_found)
            except IntegrityError as exc:
                # A login or a tenant-realms request saved the same row without our lock.
                session.rollback()
                if last_attempt:
                    raise _conflict("Another tenant with this ID or slug was just created.") from exc
        raise AssertionError("unreachable")
    except ProviderUnavailable as exc:
        session.rollback()
        LOGGER.warning("Tenant registration failed for %s: %s", tenant_id, exc)
        raise ApiError(
            "keycloak_unavailable", "Keycloak is unavailable. The tenant was not saved; try again.", 503
        ) from exc
    except TenantVaultProvisioningError as exc:
        session.rollback()
        LOGGER.warning("Tenant registration failed for %s: %s", tenant_id, exc)
        raise ApiError(
            "vault_unavailable", "Vault is unavailable. The tenant was not saved; try again.", 503
        ) from exc
    except Exception:
        session.rollback()
        raise


def _validated(tenant_id: str, slug: str, name: str) -> tuple[str, str, str]:
    try:
        # Keycloak uses lower-case UUIDs, so another spelling must not become a second tenant.
        tenant_id = str(uuid.UUID(tenant_id.strip()))
    except ValueError as exc:
        raise ApiError("invalid_tenant", "id must be the Keycloak organization UUID.", 400) from exc
    slug, name = slug.strip(), name.strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ApiError(
            "invalid_tenant", "slug must be 1 to 255 characters without spaces, '/' or ':'.", 400
        )
    if name_error := TenantService.validate_name(name):
        raise ApiError("invalid_tenant", name_error, 400)
    return tenant_id, slug, name


def _organization_found(tenant_id: str, slug: str) -> bool:
    # Two lookups: given both values, the provider falls back from ID to alias and
    # would hide that they belong to different organizations.
    directory = get_auth_provider().directory_admin
    for ref in (TenantRef(id=tenant_id), TenantRef(alias=slug)):
        try:
            found = directory.get_tenant(ref).ref
        except TenantNotFound:
            continue
        if (found.id, found.alias) != (tenant_id, slug):
            raise _conflict("The ID and slug do not belong to the same Keycloak organization.")
        return True
    return False


def _save(
    session: Session, tenant_id: str, slug: str, name: str, registered_by: str
) -> tuple[M8flowTenantModel, bool]:
    if session.get_bind().dialect.name == "postgresql":
        # ponytail: one lock for all registrations, held during the Vault and Keycloak
        # calls; lock per slug and name if registrations become frequent.
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})

    tenant = session.get(M8flowTenantModel, tenant_id, populate_existing=True)
    created = tenant is None
    if tenant is not None:
        if tenant.status != TenantStatus.ACTIVE:
            raise ApiError("tenant_not_active", "This tenant exists but is not active.", 409)
        if tenant.slug == slug:
            return tenant, False
        # An early login saves the ID as both slug and name; the name may be edited since.
        if tenant.slug != tenant.id:
            raise _conflict("This tenant is already registered with a different slug.")
        if tenant.name != tenant.id:
            name = tenant.name

    others = select(M8flowTenantModel.id).where(M8flowTenantModel.id != tenant_id)
    # Tenant lookup accepts a slug or an ID, so neither may match another tenant's slug or ID.
    same_identifier = or_(M8flowTenantModel.slug.in_((slug, tenant_id)), M8flowTenantModel.id == slug)
    if session.scalar(others.where(same_identifier).limit(1)):
        raise _conflict("Another tenant already uses this slug or ID.")
    if session.scalar(others.where(func.lower(M8flowTenantModel.name) == name.lower()).limit(1)):
        raise _conflict("A tenant with this name already exists.")

    now = datetime.now(timezone.utc)
    if tenant is None:
        tenant = M8flowTenantModel(
            id=tenant_id, status=TenantStatus.ACTIVE, created_by=registered_by, created_at=now
        )
        session.add(tenant)
    tenant.slug, tenant.name = slug, name
    tenant.modified_by, tenant.updated_at = registered_by, now
    session.flush()
    return tenant, created


def _conflict(message: str) -> ApiError:
    return ApiError("tenant_conflict", message, 409)
