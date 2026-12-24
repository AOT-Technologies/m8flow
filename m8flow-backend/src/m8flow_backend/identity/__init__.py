# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from m8flow_core.models.group import GroupModel
from m8flow_core.models.permission_assignment import PermissionAssignmentModel
from m8flow_core.models.permission_target import PermissionTargetModel
from m8flow_core.models.principal import PrincipalModel
from m8flow_core.models.tenant import M8flowTenantModel, TenantStatus
from m8flow_core.models.user import UserModel
from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel
from m8flow_backend.integrations.auth.base.roles import VALID_TENANT_ROLE_NAMES
from m8flow_backend.models.tenant_permission_seed import M8flowTenantPermissionSeedModel

LOGGER = logging.getLogger(__name__)

TIMER_SYSTEM_USERNAME = "__m8f_timer_start__"
GLOBAL_GROUP = "super-admin"
# Version 2 adds the Task Review and Home task-count grants for existing
# tenants. A tenant marked with v1 receives one canonical import on its next
# authenticated request, then the marker advances to v2.
# Version 4 adds the own-instance and process-model-file grants.
# Version 5 moves editor and viewer to own-instance read.
# Version 6 grants the "everybody" entries to every tenant role group.
# Version 7 lets editors open and submit tasks assigned to them.
# Version 8 lets tenant admins read tenant-scoped named configuration values.
# Version 9 lets submitters read task data of their own instances.
# Version 10 adds the tenant-admin message correlation grant.
# Version 11 lets tenant admins manage task assignments (task.override).
# Version 12 adds the process.cancel lifecycle grant (tenant-admin, editor).
# Version 13 adds delegated and tenant-wide reassignment grants.
TENANT_PERMISSION_SEED_VERSION = 13

# Permission-target URI macros used in config/permissions/m8flow.yml, expanded
# to the same wildcard targets m8flow-core seeds. Kept in sync with the
# YAML's documented macros (PM:ALL / PG:ALL).
_URI_MACROS = {
    "PM:ALL": "/process-models/%",
    "PG:ALL": "/process-groups/%",
}


def _normalize_target_uri(uri: str) -> str:
    """Match PermissionTargetModel.validate_uri: expand YAML macros and
    normalize the `*` wildcard to `%`, so lookups here find the exact rows the
    model stores (the model rewrites `*`->`%` on write; without the same
    rewrite on lookup, `grant()` misses existing rows and re-inserting collides
    on the (uri, command) unique constraint — the idempotency bug)."""
    resolved = _URI_MACROS.get(uri.strip(), uri.strip())
    return re.sub(r"\*", "%", resolved)


def ensure_tenant(
    session: Session,
    *,
    tenant_id: str,
    name: str | None = None,
    slug: str | None = None,
) -> M8flowTenantModel:
    tenant = session.get(M8flowTenantModel, tenant_id)
    if tenant is not None:
        return tenant
    tenant = session.scalars(
        select(M8flowTenantModel).where(M8flowTenantModel.slug == (slug or tenant_id))
    ).first()
    if tenant is not None:
        return tenant
    now = datetime.now(timezone.utc)
    tenant = M8flowTenantModel(
        id=tenant_id,
        name=name or tenant_id,
        slug=slug or tenant_id,
        status=TenantStatus.ACTIVE,
        directory_managed_lanes=True,
        created_by="system",
        modified_by="system",
        created_at=now,
        updated_at=now,
    )
    session.add(tenant)
    session.flush()
    return tenant


def find_user_by_service_identity(session: Session, *, service: str, service_id: str) -> UserModel | None:
    """The one place `(service, service_id)` -> UserModel lookups happen.

    A user is one realm plus one user id. Keycloak reached through another host (the
    internal back-channel URL rather than the public one) issues a different issuer URL
    for the same user, so an exact miss falls back to that user id in the same realm,
    most recently used first. Other realms never match.
    """
    exact = session.scalars(
        select(UserModel).where(UserModel.service == service, UserModel.service_id == service_id)
    ).first()
    if exact is not None or not service_id:
        return exact

    from m8flow_backend.auth.claims import realm_from_service

    realm = realm_from_service(service)
    same_realm = [
        user
        for user in session.scalars(select(UserModel).where(UserModel.service_id == service_id))
        if realm_from_service(user.service) == realm
    ]
    return max(same_realm, key=lambda user: (_last_used(user), user.id), default=None)


def _last_used(user: UserModel) -> float:
    """``updated_at`` as epoch seconds; naive values (SQLite, some drivers) are read as UTC, not host-local."""
    if user.updated_at is None:
        return 0.0
    stamp = user.updated_at
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def find_users_by_username(session: Session, username: str) -> list[UserModel]:
    """The one place exact-username -> UserModel lookups happen."""
    return list(session.scalars(select(UserModel).where(UserModel.username == username)).all())


def find_users_by_username_prefix(session: Session, username_prefix: str) -> list[UserModel]:
    """The one place username-prefix -> UserModel lookups happen."""
    return list(
        session.scalars(select(UserModel).where(UserModel.username.like(f"{username_prefix}%"))).all()
    )


def ensure_user(
    session: Session,
    *,
    username: str,
    service: str,
    service_id: str,
    email: str | None = None,
) -> UserModel:
    user = find_user_by_service_identity(session, service=service, service_id=service_id)
    if user is not None:
        # Keep the IdP email current: notifications (e.g. external-form links) are sent to
        # the local row, so an email changed in Keycloak must land here on next login.
        # A missing/blank email never clears the stored one.
        if email and email != user.email:
            user.email = email
            user.updated_at = datetime.now(timezone.utc)
        return user
    if username == TIMER_SYSTEM_USERNAME:
        existing_timer = session.scalars(
            select(UserModel).where(UserModel.username == TIMER_SYSTEM_USERNAME)
        ).first()
        if existing_timer is not None:
            return existing_timer
    now = datetime.now(timezone.utc)
    user = UserModel(
        username=username,
        email=email,
        service=service,
        service_id=service_id,
        display_name=username,
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    session.flush()
    principal = PrincipalModel(user_id=user.id)
    session.add(principal)
    session.flush()
    return user


def ensure_membership(session: Session, user: UserModel, active_tenant: M8flowTenantModel) -> UserModel:
    """Store the active tenant identifiers on the canonical core fields."""
    user.realm_identifier = active_tenant.id
    if active_tenant.slug and active_tenant.slug != active_tenant.id:
        user.external_org_id = active_tenant.slug
    else:
        user.external_org_id = None
    session.add(user)
    return user


@contextmanager
def super_admin_tenant_membership(
    session: Session, *, user: UserModel | None, tenant_id: str | None
) -> Iterator[None]:
    """Temporarily satisfy m8flow-core's ``ensure_user_belongs_to_tenant``
    for a super-admin acting in a tenant they are not a member of.

    Core decides membership by intersecting the tenant's {id, slug} with the
    user's {service realm, realm_identifier/external_org_id/external_user_id}. That check runs ABOVE
    core's authorization-policy seam, so `HostAuthorizationPolicy` -- which
    already allows super-admins for the RBAC guard right after it -- cannot
    reach it. The field is the only lever the host has without vendoring core.

    ``external_user_id`` is the one used because nothing else touches it:
    the host only ever writes the active realm/org fields in ``ensure_membership``,
    and core reads the external-user field solely in `tenant_users.py`.

    The grant is written in its OWN short transaction and reverted the same way
    in ``finally``. It cannot just be an in-memory attribute change: core's
    `workflow_runtime._prepare_process_instance_baseline_in_independent_session`
    opens a separate `Session` on the same engine and re-reads the user from the
    database, so an uncommitted value is invisible there and `start` still 403s.
    The revert runs whether the command succeeded or raised, so no membership
    survives the call -- a super-admin must not show up in member lists or audit
    trails as a member of every tenant they touched.

    A no-op for non-super-admins (their isolation is unchanged) and for anyone
    core already considers a member.
    """
    from m8flow_backend.authorization import actor_is_super_admin

    if user is None or not actor_is_super_admin(user):
        yield
        return
    with temporary_tenant_membership(session, user=user, tenant_id=tenant_id):
        yield


@contextmanager
def temporary_tenant_membership(
    session: Session, *, user: UserModel | None, tenant_id: str | None
) -> Iterator[None]:
    """The grant behind `super_admin_tenant_membership`, without the super-admin gate.

    The caller must already have established that `user` may act in `tenant_id`:
    a super-admin, or a background job (the NATS consumer) that matched the user to
    the tenant through the host's own rules. Unlike `ensure_membership`, it leaves
    active realm/org fields alone, so a multi-org user's active tenant is unchanged afterwards.
    """
    if user is None or not tenant_id or not str(tenant_id).strip():
        yield
        return

    from m8flow_core.services.tenant_users import (
        tenant_identifiers_for,
        user_belongs_to_tenant,
    )

    normalized_tenant_id = str(tenant_id).strip()
    # Reuse core's own rule rather than reimplementing it -- if core already
    # considers this user a member, write nothing at all.
    if user_belongs_to_tenant(user, tenant_identifiers_for(session, normalized_tenant_id)):
        yield
        return

    # ponytail: the grant is a committed column value for the duration of one
    # command, so concurrent super-admin writes to DIFFERENT tenants by the SAME
    # user could interleave (last writer wins, then each reverts to `previous`).
    # Revisit only if core ever exposes a membership seam the way it already
    # does for its authorization policy (authorization_policy_scope).
    previous = user.external_user_id
    user_id = user.id
    _write_tenant_field_3(session, user_id=user_id, value=normalized_tenant_id)
    try:
        yield
    finally:
        _write_tenant_field_3(session, user_id=user_id, value=previous)


def _write_tenant_field_3(session: Session, *, user_id: int, value: str | None) -> None:
    """Set ``external_user_id`` and COMMIT it, so the independent session
    core opens can read it.

    Core's `workflow_runtime._prepare_process_instance_baseline_in_independent_session`
    re-reads the user through its own `Session` on the same engine, so an
    in-memory attribute -- or even a flush inside the caller's still-open
    transaction -- is invisible to it.

    The commit is on the caller's own session rather than a second connection:
    a separate connection deadlocks against the request's open write
    transaction (SQLite gives "database is locked"). Committing here does flush
    the caller's in-flight work early, which is acceptable because this only
    runs immediately before a core write command that is about to commit
    anyway, and the paired revert in ``finally`` runs on both success and
    failure.
    """
    user = session.get(UserModel, user_id)
    if user is None:
        return
    user.external_user_id = value
    session.add(user)
    session.commit()


def sync_groups(
    session: Session,
    *,
    user: UserModel,
    group_identifiers: list[str],
    tenant_id: str,
) -> bool:
    changed = False
    desired: set[str] = set()
    for identifier in group_identifiers:
        normalized = identifier.strip()
        if not normalized:
            continue
        if ":" not in normalized:
            if normalized != GLOBAL_GROUP:
                continue
            desired.add(normalized)
            continue
        desired.add(normalized)

    for identifier in desired:
        group = _ensure_group(session, identifier)
        assignment = session.scalars(
            select(UserGroupAssignmentModel).where(
                UserGroupAssignmentModel.user_id == user.id,
                UserGroupAssignmentModel.group_id == group.id,
            )
        ).first()
        if assignment is None:
            from m8flow_core.services.authorization import add_user_to_group

            # Core owns the conflict-safe membership insert. The preliminary
            # lookup is retained only to report whether this synchronization
            # changed the local view.
            add_user_to_group(
                session,
                user_id=user.id,
                group_identifier=group.identifier,
                group_name=group.name,
            )
            changed = True
    return changed


def _find_directory_member(directory, tenant_ref, user: UserModel):
    """Confirm membership for the stable provider subject, even after a rename."""
    from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, UserNotFound

    try:
        member = directory.get_member(username=user.username, tenant_ref=tenant_ref)
    except UserNotFound:
        member = None
    if member is not None and member.subject == user.service_id:
        return member

    # A username lookup can miss a renamed member. Verify the tenant's
    # paginated roster before treating the old subject as removed.
    seen_subjects: set[str] = set()
    offset = 0
    while True:
        members = directory.list_members(tenant_ref=tenant_ref, limit=100, offset=offset)
        for candidate in members:
            if candidate.subject == user.service_id:
                return candidate
            if candidate.subject in seen_subjects:
                raise ProviderUnavailable("Directory membership pagination did not advance")
            seen_subjects.add(candidate.subject)
        if len(members) < 100:
            raise UserNotFound(user.username)
        offset += len(members)



def refresh_directory_task_memberships(
    session: Session, *, user: UserModel, tenant: M8flowTenantModel,
) -> str | None:
    """Replace this tenant's role/lane memberships with a confirmed directory snapshot.

    Return a release reason for disabled or removed users. Provider failures
    propagate before any membership changes so a failed lookup cannot revoke access.
    """
    from m8flow_backend.integrations.auth import get_auth_provider
    from m8flow_backend.integrations.auth.base.errors import CapabilityNotSupported, UserNotFound
    from m8flow_backend.integrations.auth.base.models import TenantRef
    from m8flow_backend.integrations.auth.core import AuthService
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id

    # FOR NO KEY UPDATE serializes membership syncs without blocking foreign-key
    # checks on the user row, e.g. Core inserting a process instance in its own session.
    session.scalars(select(UserModel).where(UserModel.id == user.id).with_for_update(key_share=True)).one()
    try:
        directory = AuthService(get_auth_provider()).directory_admin
    except AttributeError as exc:
        raise CapabilityNotSupported("The provider has no authoritative tenant directory") from exc
    tenant_ref = TenantRef(id=tenant.id, alias=tenant.slug)
    reason = None
    roles: set[str] = set()
    lanes: list[str] = []
    try:
        member = _find_directory_member(directory, tenant_ref, user)
    except UserNotFound:
        reason = "owner_removed"
    else:
        if not member.enabled:
            reason = "owner_inactive"
        else:
            if member.username:
                user.username = member.username
            groups = directory.list_member_groups(username=user.username, tenant_ref=tenant_ref)
            lanes = [group.identifier for group in groups]
            for group in groups:
                roles.update(directory.roles_for_group(group))
    role_identifiers = {
        f"{tenant.id}:{role}" for role in roles if role in VALID_TENANT_ROLE_NAMES
    }
    lane_ids = {
        resolve_lane_assignment_id(lane, tenant_id=tenant.id) for lane in lanes
    }
    current = session.execute(
        select(GroupModel.id, GroupModel.identifier, GroupModel.authorization_key)
        .join(UserGroupAssignmentModel, UserGroupAssignmentModel.group_id == GroupModel.id)
        .where(UserGroupAssignmentModel.user_id == user.id)
    ).all()
    removed_group_ids = [
        group_id for group_id, identifier, key in current
        if identifier and identifier.startswith(f"{tenant.id}:")
        and (
            group_id not in lane_ids
            if (
                (key or "").startswith("authorization:lane:")
                or group_id == resolve_lane_assignment_id(
                    identifier.split(":", 1)[1], tenant_id=tenant.id,
                )
            )
            else identifier not in role_identifiers
        )
    ]
    if removed_group_ids:
        session.execute(delete(UserGroupAssignmentModel).where(
            UserGroupAssignmentModel.user_id == user.id,
            UserGroupAssignmentModel.group_id.in_(removed_group_ids),
        ))
    sync_groups(session, user=user, group_identifiers=sorted(role_identifiers), tenant_id=tenant.id)
    sync_lane_groups(session, user=user, tenant_id=tenant.id, lane_group_identifiers=lanes)
    session.flush()
    session.expire(user, ["groups"])
    return reason



def _ensure_user_group_assignment(
    session: Session,
    *,
    user_id: int,
    group_id: int,
) -> bool:
    """Insert one membership without making concurrent syncs fail.

    Lane groups intentionally use a separate authorization key from ordinary
    RBAC groups, so the core ``add_user_to_group`` helper cannot be used here:
    it would resolve/create the RBAC group instead of this existing lane group.
    Keep the lane-group identity and protect only the assignment insert with a
    savepoint. A concurrent request may win between the lookup and insert; in
    that case the savepoint is rolled back and the now-existing assignment is
    treated as the idempotent result. Other integrity failures are re-raised.
    """
    assignment = session.scalars(
        select(UserGroupAssignmentModel).where(
            UserGroupAssignmentModel.user_id == user_id,
            UserGroupAssignmentModel.group_id == group_id,
        )
    ).first()
    if assignment is not None:
        return False

    try:
        with session.begin_nested():
            session.add(
                UserGroupAssignmentModel(
                    user_id=user_id,
                    group_id=group_id,
                )
            )
            session.flush()
    except IntegrityError:
        assignment = session.scalars(
            select(UserGroupAssignmentModel).where(
                UserGroupAssignmentModel.user_id == user_id,
                UserGroupAssignmentModel.group_id == group_id,
            )
        ).first()
        if assignment is None:
            raise
        return False
    return True


def remove_lane_membership(session: Session, *, user_id: int, group_id: int) -> None:
    """Remove a directory-disproved membership in the already validated task lane."""
    session.execute(delete(UserGroupAssignmentModel).where(
        UserGroupAssignmentModel.user_id == user_id,
        UserGroupAssignmentModel.group_id == group_id,
    ))
    session.flush()



def sync_lane_groups(
    session: Session,
    *,
    user: UserModel,
    tenant_id: str,
    lane_group_identifiers: list[str],
) -> bool:
    """Materialize directory groups as core workflow-lane memberships.

    m8flow-core uses a deterministic, tenant-scoped group id for a lane name, while
    normal RBAC synchronization creates ordinary database groups. Keep the
    two concerns separate: these assignments are only used by the workflow
    task reconciler and do not grant any permission by themselves.
    """
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id

    changed = False
    for identifier in dict.fromkeys(lane_group_identifiers):
        lane_name = str(identifier).strip().strip("/").split("/")[-1].strip()
        if not lane_name:
            continue
        lane_group_identifier = f"{tenant_id}:{lane_name}"
        lane_group_id = resolve_lane_assignment_id(lane_name, tenant_id=tenant_id)
        group = session.get(GroupModel, lane_group_id)
        if group is None:
            group = GroupModel(
                id=lane_group_id,
                name=lane_group_identifier,
                identifier=lane_group_identifier,
                authorization_key=f"authorization:lane:{lane_group_id}",
            )
            session.add(group)
            session.flush()
        if group.identifier == lane_name and tenant_id:
            group.name = lane_group_identifier
            group.identifier = lane_group_identifier
            session.flush()
        elif (
            isinstance(group.identifier, str)
            and group.identifier.casefold() == lane_group_identifier.casefold()
        ):
            # m8flow-core canonicalizes lane identifiers to lowercase,
            # while directory group names preserve their display casing.
            # Treat that case-only difference as the same tenant-scoped lane
            # group and retain the directory spelling for local readability.
            if group.identifier != lane_group_identifier or group.name != lane_group_identifier:
                group.name = lane_group_identifier
                group.identifier = lane_group_identifier
                session.flush()
        elif group.identifier != lane_group_identifier:
            LOGGER.warning(
                "Skipping lane group id collision for %s (existing identifier=%s)",
                lane_group_identifier,
                group.identifier,
            )
            continue
        if not group.authorization_key:
            group.authorization_key = f"authorization:lane:{group.id}"
            session.flush()
        changed = _ensure_user_group_assignment(
            session,
            user_id=user.id,
            group_id=lane_group_id,
        ) or changed
    session.flush()
    return changed


@dataclass
class _YamlGrantCache:
    """In-memory grant rows for one ``import_yaml`` pass.

    Without a cache each ``grant()`` issues a permission_target lookup by
    (uri, command) and a permission_assignment lookup — thousands of
    round-trips for an idempotent no-op.
    """

    session: Session
    targets: dict[tuple[str, str | None, str | None, str | None], PermissionTargetModel] = field(
        default_factory=dict
    )
    assignments: dict[tuple[int, int, str], PermissionAssignmentModel] = field(default_factory=dict)

    @classmethod
    def load(cls, session: Session) -> _YamlGrantCache:
        cache = cls(session=session)
        cache.targets = {
            (
                row.resource_type,
                row.resource_id,
                row.command,
            ): row
            for row in session.scalars(select(PermissionTargetModel)).all()
        }
        cache.assignments = {
            (row.principal_id, row.permission_target_id, row.permission): row
            for row in session.scalars(select(PermissionAssignmentModel)).all()
        }
        return cache

    def target(
        self,
        uri: str,
        command: str | None,
        *,
        resource_type: str | None = None,
        resource_id: str | int | None = None,
    ) -> PermissionTargetModel:
        normalized_id = str(resource_id).strip() if resource_id is not None else _normalize_target_uri(uri)
        normalized_type = resource_type.strip() if resource_type is not None else "tenant"
        key = (normalized_type, normalized_id, command.strip() if command is not None else None)
        existing = self.targets.get(key)
        if existing is not None:
            return existing
        # Core owns target identity and its database-native conflict-safe
        # get-or-create implementation. URI targets remain the compatibility
        # path used by m8flow.yml; resource targets are supported for future
        # permission entries without creating a second host-side algorithm.
        from m8flow_core.services.authorization import find_or_create_permission_target

        created = find_or_create_permission_target(
            self.session,
            command=key[2],
            resource_type=key[0],
            resource_id=key[1],
        )
        self.targets[key] = created
        return created

    def assignment(
        self,
        *,
        principal: PrincipalModel,
        target: PermissionTargetModel,
        permission: str,
        grant_type: str,
    ) -> PermissionAssignmentModel:
        key = (principal.id, target.id, permission)
        existing = self.assignments.get(key)
        if existing is not None:
            # Same value is a no-op. Assigning anyway dirties the row and
            # every authenticated request would UPDATE hundreds of
            # permission_assignment rows (row locks under Home's parallel
            # GETs).
            if existing.grant_type != grant_type:
                existing.grant_type = grant_type
            return existing
        group = self.session.get(GroupModel, principal.group_id)
        if group is None:
            raise RuntimeError(f"Permission principal {principal.id} is not attached to a group")

        created = _grant_permission_for_existing_principal(
            self.session,
            principal=principal,
            target=target,
            permission=permission,
            grant_type=grant_type,
        )
        self.assignments[key] = created
        return created


def _grant_permission_for_existing_principal(
    session: Session,
    *,
    principal: PrincipalModel,
    target: PermissionTargetModel,
    permission: str,
    grant_type: str,
) -> PermissionAssignmentModel:
    """Grant a permission without depending on core's private assignment API.

    The public core helper resolves a group by identifier. That is sufficient
    for the normal schema, where identifiers are unique. Older databases can
    temporarily contain both a workflow-lane group and an IdP/RBAC group with
    the same identifier, so use the exact principal in that narrow case.
    """
    group = session.get(GroupModel, principal.group_id)
    if group is None:
        raise RuntimeError(f"Permission principal {principal.id} is not attached to a group")

    matching_group_ids = list(
        session.scalars(
            select(GroupModel.id)
            .where(GroupModel.identifier == group.identifier)
            .limit(2)
        ).all()
    )
    if matching_group_ids == [group.id]:
        from m8flow_core.services.authorization import grant_permission_to_group

        return grant_permission_to_group(
            session,
            group_identifier=group.identifier,
            group_name=group.name,
            command=target.command,
            resource_type=target.resource_type,
            resource_id=target.resource_id,
            permission=permission,
            grant_type=grant_type,
        )

    # A duplicate identifier is a legacy lane/RBAC compatibility case. Core's
    # public group helper cannot select a specific row there, so preserve the
    # principal selected by the host and keep the insert conflict-safe locally.
    existing = session.scalars(
        select(PermissionAssignmentModel).where(
            PermissionAssignmentModel.principal_id == principal.id,
            PermissionAssignmentModel.permission_target_id == target.id,
            PermissionAssignmentModel.permission == permission,
        )
    ).first()
    if existing is not None:
        existing.grant_type = grant_type
        return existing

    assignment = PermissionAssignmentModel(
        principal_id=principal.id,
        permission_target_id=target.id,
        permission=permission,
        grant_type=grant_type,
    )
    try:
        with session.begin_nested():
            session.add(assignment)
            session.flush()
    except IntegrityError:
        existing = session.scalars(
            select(PermissionAssignmentModel).where(
                PermissionAssignmentModel.principal_id == principal.id,
                PermissionAssignmentModel.permission_target_id == target.id,
                PermissionAssignmentModel.permission == permission,
            )
        ).first()
        if existing is None:
            raise
        existing.grant_type = grant_type
        return existing
    return assignment


def grant(
    session: Session,
    *,
    principal: PrincipalModel,
    uri: str,
    permission: str,
    grant_type: str = "permit",
    command: str | None = None,
    resource_type: str | None = None,
    resource_id: str | int | None = None,
    cache: _YamlGrantCache | None = None,
) -> PermissionAssignmentModel:
    uri = _normalize_target_uri(uri)
    # Core 0.2.1 makes command part of the canonical permission-target row.
    # Older YAML entries omitted it; the permission verb is the stable command
    # identity for those legacy route grants.
    command = command or permission
    resource_type = resource_type or "tenant"
    resource_id = str(resource_id).strip() if resource_id is not None else uri
    if cache is not None:
        target = cache.target(
            uri,
            command,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        return cache.assignment(
            principal=principal,
            target=target,
            permission=permission,
            grant_type=grant_type,
        )
    from m8flow_core.services.authorization import find_or_create_permission_target

    target = find_or_create_permission_target(
        session,
        command=command,
        resource_type=resource_type,
        resource_id=resource_id,
    )
    existing = session.scalars(
        select(PermissionAssignmentModel).where(
            PermissionAssignmentModel.principal_id == principal.id,
            PermissionAssignmentModel.permission_target_id == target.id,
            PermissionAssignmentModel.permission == permission,
        )
    ).first()
    if existing is not None:
        existing.grant_type = grant_type
        return existing
    group = session.get(GroupModel, principal.group_id)
    if group is not None:
        return _grant_permission_for_existing_principal(
            session,
            principal=principal,
            target=target,
            permission=permission,
            grant_type=grant_type,
        )
    raise RuntimeError(f"Permission principal {principal.id} is not attached to a group")


def import_yaml(session: Session | Any = None, *, tenant_id: str | None = None, yaml_path: str | None = None) -> None:
    if session is None or not hasattr(session, "get"):
        from flask import g

        from m8flow_backend.db import current_session

        session = current_session()
        tenant_id = tenant_id or getattr(g, "m8flow_tenant_id", None)
    import yaml

    path = yaml_path or os.environ.get("M8FLOW_PERMISSIONS_YAML")
    if path is None:
        path = str(
            Path_from_package()
        )
    with open(path, encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    groups = document.get("groups") or {}
    permissions = document.get("permissions") or {}
    grant_cache = _YamlGrantCache.load(session)
    # One SELECT per distinct group/principal for this pass. The YAML file
    # repeats the same role names on tens of permission specs; looking them
    # up each time was ~400 round-trips on every authenticated request.
    groups_by_identifier: dict[str, GroupModel] = {}
    principals_by_group_id: dict[int, PrincipalModel] = {}

    def _group(identifier: str) -> GroupModel:
        cached = groups_by_identifier.get(identifier)
        if cached is not None:
            return cached
        group = _ensure_group(session, identifier)
        groups_by_identifier[identifier] = group
        return group

    def _principal_for(group: GroupModel) -> PrincipalModel:
        cached = principals_by_group_id.get(group.id)
        if cached is not None:
            return cached
        from m8flow_core.services.authorization import find_or_create_principal_for_group

        principal = find_or_create_principal_for_group(session, group_id=group.id)
        principals_by_group_id[group.id] = principal
        return principal

    for group_name in groups:
        identifier = group_name if group_name == GLOBAL_GROUP else (
            f"{tenant_id}:{group_name}" if tenant_id and ":" not in group_name else group_name
        )
        if ":" not in identifier and identifier != GLOBAL_GROUP:
            continue
        _group(identifier)
    for _name, spec in permissions.items():
        uris = spec.get("uri")
        if isinstance(uris, str):
            uris = [uris]
        actions = spec.get("actions") or ["read"]
        command = spec.get("command")
        resource_type = spec.get("resource_type")
        resource_id = spec.get("resource_id")
        group_names = spec.get("groups") or []
        for group_name in group_names:
            identifier = group_name if group_name == GLOBAL_GROUP else (
                f"{tenant_id}:{group_name}" if tenant_id and ":" not in str(group_name) else str(group_name)
            )
            if identifier == "everybody" or (
                ":" not in identifier and identifier != GLOBAL_GROUP and identifier != "everybody"
            ):
                if identifier != "everybody":
                    continue
                identifier = f"{tenant_id}:user" if tenant_id else identifier
            identifiers = [identifier]
            if group_name == "everybody" and tenant_id:
                # Logins sync only the tenant role groups (auth.resolve), never an
                # everybody group, so its grants reach members through each role.
                identifiers += [f"{tenant_id}:{role}" for role in sorted(VALID_TENANT_ROLE_NAMES)]
            for identifier in identifiers:
                principal = _principal_for(_group(identifier))
                for uri in uris or []:
                    for action in actions:
                        grant(
                            session,
                            principal=principal,
                            uri=str(uri),
                            permission=str(action),
                            command=command,
                            resource_type=resource_type,
                            resource_id=resource_id,
                            cache=grant_cache,
                        )
    if tenant_id:
        from m8flow_core.services.authorization import ensure_v1_role

        ensure_v1_role(session, tenant_id=tenant_id, role_name="admin")
        if yaml_path is None:
            # Only the canonical/default seed can mark the tenant current.
            # Explicit yaml_path imports may be partial or test-specific; if
            # they advanced this marker, auth sync could skip the canonical
            # grants needed by normal application authorization.
            _record_tenant_permission_seed(session, tenant_id=str(tenant_id))


# The lifecycle grant check is deliberately stricter than a generic YAML seed
# marker: both roles that may execute lifecycle operations must be materialized.
_LIFECYCLE_COMMANDS = frozenset(
    {"process.suspend", "process.resume", "process.retry", "process.terminate", "process.cancel"}
)
_LIFECYCLE_GRANT_ROLES = ("editor", "tenant-admin")
_TASK_GRANT_ROLES = ("editor", "reviewer", "submitter", "tenant-admin")
_PROCESS_START_GRANT_ROLES = ("editor", "submitter", "tenant-admin")
_HOME_TASK_COUNT_GRANT_ROLES = ("reviewer", "submitter", "tenant-admin")
_TASK_REVIEW_READ_GRANT_ROLES = ("reviewer", "submitter", "tenant-admin")
_TASK_REVIEW_SUBMIT_GRANT_ROLES = ("reviewer", "submitter", "tenant-admin")
_MCP_TOOLS_GRANT_ROLES = ("tenant-admin",)


def _missing_permission_grants(
    session: Session,
    *,
    tenant_id: str,
    roles: tuple[str, ...],
    commands: tuple[str | None, ...],
    resource_type: str | None = None,
    resource_id: str | None = None,
    permission: str = "execute",
) -> tuple[str, ...]:
    if not tenant_id or not str(tenant_id).strip():
        return tuple(
            f"{role}:{command or 'route'}"
            for role in roles
            for command in commands
        )
    group_identifiers = tuple(f"{str(tenant_id).strip()}:{role}" for role in roles)
    command_values = [command for command in commands if command is not None]
    command_filter = []
    if command_values:
        command_filter.append(PermissionTargetModel.command.in_(command_values))
    if None in commands:
        command_filter.append(PermissionTargetModel.command.is_(None))
    query = select(GroupModel.identifier, PermissionTargetModel.command).select_from(
        PermissionAssignmentModel
    ).join(
        PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id
    ).join(
        GroupModel, GroupModel.id == PrincipalModel.group_id
    ).join(
        PermissionTargetModel, PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id
    ).where(
        GroupModel.identifier.in_(group_identifiers),
        PermissionAssignmentModel.permission == permission,
        PermissionAssignmentModel.grant_type == "permit",
        or_(*command_filter),
    )
    if resource_type is not None:
        query = query.where(PermissionTargetModel.resource_type == resource_type)
    if resource_id is not None:
        query = query.where(PermissionTargetModel.resource_id == resource_id)
    rows = session.execute(query).all()
    present = {(identifier, command) for identifier, command in rows}
    expected = {
        (identifier, command)
        for identifier in group_identifiers
        for command in commands
    }
    return tuple(
        sorted(f"{identifier}:{command or 'route'}" for identifier, command in expected - present)
    )


def missing_lifecycle_execute_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return lifecycle grants missing for the seeded tenant roles.

    Lifecycle authorization requires an explicit command-specific ``execute``
    permit. A command-less target, legacy ``create`` assignment, or explicit
    deny is not a usable lifecycle grant.
    """
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_LIFECYCLE_GRANT_ROLES,
        commands=tuple(sorted(_LIFECYCLE_COMMANDS)),
    )


def missing_task_execute_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return missing task-route grants for task-working roles.

    Core sends ``task.claim`` and ``task.complete`` as commands, but the host
    YAML intentionally models both operations with one tenant-scoped
    ``/tasks/%`` route grant. ``grant()`` derives the stored target command
    ``execute`` when the YAML entry omits ``command``; task authorization does
    not require a command-specific target match.
    """
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_TASK_GRANT_ROLES,
        commands=("execute",),
        resource_type="tenant",
        resource_id="/tasks/%",
    )


def missing_process_start_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return canonical process-start grants missing for process-running roles.

    The process-start route is represented by a tenant-scoped wildcard target;
    its action and target command are distinct (``start`` and
    ``process.start``). Checking it here makes the existing-tenant reseed gate
    repair rows created before command-aware target identity was introduced.
    """
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_PROCESS_START_GRANT_ROLES,
        commands=("process.start",),
        resource_type="tenant",
        resource_id="/process-models/%",
        permission="start",
    )


def missing_home_task_count_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return task-count read grants missing for roles that work tasks."""
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_HOME_TASK_COUNT_GRANT_ROLES,
        commands=("read",),
        resource_type="tenant",
        resource_id="/m8flow/home-task-count",
        permission="read",
    )


def missing_task_review_read_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return explicit inbox-read grants missing for task-working roles."""
    missing_inbox = _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_TASK_REVIEW_READ_GRANT_ROLES,
        commands=("read",),
        resource_type="tenant",
        resource_id="/m8flow/task-review-access",
        permission="read",
    )
    missing_details = _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_TASK_REVIEW_READ_GRANT_ROLES,
        commands=("read",),
        resource_type="tenant",
        resource_id="/m8flow/task-review-access/%",
        permission="read",
    )
    return missing_inbox + missing_details


def missing_task_review_submit_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Return missing Task Review submission grants for task-working roles."""
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_TASK_REVIEW_SUBMIT_GRANT_ROLES,
        commands=("create",),
        resource_type="tenant",
        resource_id="/m8flow/task-review-access/%/submit",
        permission="create",
    )


def missing_mcp_tools_grants(session: Session, *, tenant_id: str) -> tuple[str, ...]:
    """Restore the MCP Tools execute grant for tenants created before that grant existed.

    The ``/m8flow/mcp-tools*`` routes gate on YAML grants only (no group fallback), so
    a tenant whose grants were materialized before they existed would 403 its own
    tenant-admins. All three MCP Tools grants arrive in the same ``import_yaml`` pass,
    so the execute grant stands in for the set.
    """
    return _missing_permission_grants(
        session,
        tenant_id=tenant_id,
        roles=_MCP_TOOLS_GRANT_ROLES,
        commands=("create",),
        resource_type="tenant",
        resource_id="/m8flow/mcp-tools/execute",
        permission="create",
    )


def tenant_permission_seed_current(session: Session, *, tenant_id: str) -> bool:
    """Whether this tenant has completed the current canonical YAML seed pass.

    This is an explicit version marker, not a grant-presence heuristic: removing
    or denying an individual permission after the seed will not trigger a
    request-time re-import.
    """
    if not tenant_id or not str(tenant_id).strip():
        return False
    marker = session.get(M8flowTenantPermissionSeedModel, str(tenant_id).strip())
    return marker is not None and marker.seed_version >= TENANT_PERMISSION_SEED_VERSION


def _record_tenant_permission_seed(session: Session, *, tenant_id: str) -> None:
    """Upsert the current seed marker without a read-then-insert race."""
    table = M8flowTenantPermissionSeedModel.__table__
    values = {"m8f_tenant_id": tenant_id, "seed_version": TENANT_PERMISSION_SEED_VERSION}
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        marker = session.get(M8flowTenantPermissionSeedModel, tenant_id)
        if marker is None:
            session.add(M8flowTenantPermissionSeedModel(**values))
        else:
            marker.seed_version = max(marker.seed_version, TENANT_PERMISSION_SEED_VERSION)
        return

    statement = insert(table).values(**values)
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[table.c.m8f_tenant_id],
            set_={"seed_version": statement.excluded.seed_version},
        )
    )


def allocate_lane_group_id(lane_name: str, tenant_id: str | None = None) -> int:
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id

    return resolve_lane_assignment_id(lane_name, tenant_id=tenant_id)


def ensure_group(session: Session | str, identifier: str | None = None, **_kwargs) -> GroupModel:
    if identifier is None or isinstance(session, str):
        from m8flow_backend.db import current_session

        identifier = session if isinstance(session, str) else identifier
        session = current_session()
    return _ensure_group(session, identifier)


def _ensure_group(session: Session, identifier: str) -> GroupModel:
    # Lane groups are local workflow subjects and may share their display
    # identifier with a tenant RBAC group. Prefer the IdP-backed group when
    # both rows exist so YAML permissions never attach to the lane-only row.
    rbac_group = session.scalars(
        select(GroupModel)
        .where(
            GroupModel.identifier == identifier,
            GroupModel.authorization_key == f"authorization:{identifier}",
        )
        .order_by(GroupModel.id)
    ).first()
    if rbac_group is not None:
        return rbac_group

    existing = session.scalars(
        select(GroupModel).where(GroupModel.identifier == identifier).order_by(GroupModel.id)
    ).first()
    if existing is not None:
        # Core's public helper intentionally resolves by identifier first,
        # which is ambiguous when a legacy lane row already exists. Use its
        # stable authorization key to create the missing RBAC row without
        # reusing the lane row.
        return _create_rbac_group_for_existing_lane(session, identifier)

    from m8flow_core.services.authorization import find_or_create_group

    return find_or_create_group(
        session,
        identifier=identifier,
        name=identifier,
    )


def _create_rbac_group_for_existing_lane(session: Session, identifier: str) -> GroupModel:
    """Create or retrieve the RBAC row when a lane row has the same identifier.

    This is deliberately kept in the host because core's public group helper
    resolves by identifier and cannot distinguish two legacy rows with the
    same identifier. The authorization key is the stable identity for this
    compatibility case.
    """
    authorization_key = f"authorization:{identifier}"
    existing = session.scalars(
        select(GroupModel).where(GroupModel.authorization_key == authorization_key)
    ).first()
    if existing is not None:
        return existing

    group = GroupModel(
        identifier=identifier,
        name=identifier,
        authorization_key=authorization_key,
    )
    try:
        with session.begin_nested():
            session.add(group)
            session.flush()
    except IntegrityError:
        existing = session.scalars(
            select(GroupModel).where(GroupModel.authorization_key == authorization_key)
        ).first()
        if existing is None:
            raise
        return existing
    return group


def Path_from_package() -> str:
    from pathlib import Path

    return str(Path(__file__).resolve().parents[1] / "config" / "permissions" / "m8flow.yml")


def ensure_tenant_exists(tenant_id: str | None) -> None:
    """Validate that the tenant row exists; raise if missing to enforce pre-provisioning.

    Tenant provisioning and validation belong to the identity module.
    """
    if not tenant_id:
        from m8flow_backend.auth.tenant_context import TENANT_CLAIM

        raise RuntimeError(
            f"Missing tenant id. Ensure the token contains {TENANT_CLAIM} (or set tenant in request context)."
        )

    from flask import g
    from m8flow_core.models.tenant import M8flowTenantModel

    session = getattr(g, "db_session", None)
    tenant = session.get(M8flowTenantModel, tenant_id) if session is not None else None

    if tenant is None:
        raise RuntimeError(
            f"Tenant '{tenant_id}' does not exist. Create it in m8flow_tenant before using M8Flow."
        )


def _tenant_row_exists(session: Session, tenant_id: str, slug_value: str) -> bool:
    if session.get(M8flowTenantModel, tenant_id) is not None:
        return True
    return (
        session.scalars(select(M8flowTenantModel).where(M8flowTenantModel.slug == slug_value)).first() is not None
    )


def _ensure_tenant_and_vault_identity(session: Session, *, tenant_id: str, display_name: str, slug_value: str) -> None:
    from m8flow_backend.secrets.provisioning import TenantVaultProvisioningError, provision_vault_identity_if_enabled

    existed = _tenant_row_exists(session, tenant_id, slug_value)
    tenant = ensure_tenant(session, tenant_id=tenant_id, name=display_name, slug=slug_value)
    if existed:
        return
    try:
        provision_vault_identity_if_enabled(tenant_id)
    except TenantVaultProvisioningError:
        session.delete(tenant)
        session.flush()
        raise


def create_tenant_if_not_exists(
    tenant_id: str,
    name: str | None = None,
    slug: str | None = None,
) -> None:
    """Create a tenant row if it does not exist (e.g. after creating a Keycloak realm).
    When slug is provided (e.g. realm name), it is used for M8flowTenantModel.slug;
    otherwise slug defaults to tenant_id (backward compatible).

    Tenant provisioning belongs to the identity module.
    """
    if not tenant_id or not tenant_id.strip():
        return
    tenant_id = tenant_id.strip()
    display_name = (name or tenant_id).strip()
    slug_value = (slug or tenant_id).strip()

    from flask import g

    session = getattr(g, "db_session", None)
    if session is None:
        from m8flow_backend.db import session_scope

        with session_scope() as scoped:
            _ensure_tenant_and_vault_identity(
                scoped, tenant_id=tenant_id, display_name=display_name, slug_value=slug_value
            )
        LOGGER.info("Created tenant row for tenant_id=%s name=%s slug=%s", tenant_id, display_name, slug_value)
        return
    _ensure_tenant_and_vault_identity(
        session, tenant_id=tenant_id, display_name=display_name, slug_value=slug_value
    )
    LOGGER.info("Created tenant row for tenant_id=%s name=%s slug=%s", tenant_id, display_name, slug_value)
