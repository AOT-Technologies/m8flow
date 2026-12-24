# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Task Review assignment operations and tenant directory lookup."""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from m8flow_backend import identity
from m8flow_backend.authorization import actor_is_super_admin, can_reassign_any_task
from m8flow_backend.errors import ApiError, map_bpmn_error
from m8flow_backend.integrations.auth import get_auth_provider
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, UserNotFound
from m8flow_backend.integrations.auth.base.models import Group, TenantRef, User
from m8flow_backend.integrations.auth.core import AuthService
from m8flow_core import api
from m8flow_core.errors import BpmnCoreError
from m8flow_core.models.tenant import M8flowTenantModel
from m8flow_core.models.user import UserModel
from m8flow_core.models.work_item import WorkItemModel


_TENANT_MEMBERS = '__tenant_members__'


def _directory_groups(
    session: Session, task: WorkItemModel, actor: UserModel
) -> tuple[Any, TenantRef, list[Group], Group | None]:
    tenant = session.get(M8flowTenantModel, task.m8f_tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Tenant not found", 404)
    directory = AuthService(get_auth_provider()).directory_admin
    tenant_ref = TenantRef(id=tenant.id, alias=tenant.slug)
    groups = directory.list_groups(tenant_ref)
    lane = task.lane_assignment
    original = [
        group for group in groups
        if lane is not None and lane.identifier is not None
        and f"{tenant.id}:{group.identifier}".casefold() == lane.identifier.casefold()
    ]
    original_group = original[0] if len(original) == 1 else None
    visible_groups = groups if can_reassign_any_task(session, actor, task.m8f_tenant_id) else ([original_group] if original_group else [])
    return directory, tenant_ref, visible_groups, original_group


def _group_key(group: Group) -> str:
    return group.path or group.identifier


def _directory_group(groups: list[Group], group_key: str) -> Group:
    matches = [group for group in groups if _group_key(group) == group_key]
    if len(matches) != 1:
        raise ApiError("forbidden", "That group is unavailable for this task", 403)
    return matches[0]


def assignee_choices(
    session: Session, *, task: WorkItemModel, actor: UserModel, group_key: str | None,
    query: str,
) -> dict[str, Any]:
    try:
        directory, tenant_ref, groups, original = _directory_groups(session, task, actor)
        broad = can_reassign_any_task(session, actor, task.m8f_tenant_id)
        tenant_members = broad and (group_key == _TENANT_MEMBERS or (not group_key and original is None))
        selected = None if tenant_members else (_directory_group(groups, group_key) if group_key else original)
        if selected is None and len(groups) == 1 and not tenant_members:
            selected = groups[0]
        if tenant_members:
            members = directory.list_members(tenant_ref=tenant_ref, query=query, limit=100)
        else:
            members = directory.list_group_members(selected) if selected is not None else []
    except ProviderUnavailable as exc:
        raise ApiError("directory_unavailable", "The tenant directory is unavailable", 503) from exc
    needle = query.strip().casefold()
    owner = task.actual_owner
    owner_subject = owner.service_id if owner is not None else None
    choices = [
        {"username": member.username, "subject": member.subject,
         "name": member.display_name or member.username,
         "current": owner_subject is not None and member.subject == owner_subject}
        for member in members
        if member.enabled and member.username and member.subject != actor.service_id
        and (needle in member.username.casefold() or needle in (member.display_name or "").casefold())
    ]
    choices_by_group = [{"id": _group_key(group), "name": group.identifier} for group in groups]
    if broad:
        choices_by_group.append({"id": _TENANT_MEMBERS, "name": "All tenant members"})
    return {
        "groups": choices_by_group,
        "group": _TENANT_MEMBERS if tenant_members else (_group_key(selected) if selected is not None else None),
        "users": choices[:100],
    }


def _ensure_user(session: Session, member: User, issuer: str) -> UserModel:
    assert member.username is not None
    try:
        with session.begin_nested():
            user = identity.ensure_user(
                session, service=issuer, service_id=member.subject,
                username=member.username, email=member.email,
            )
            if member.display_name:
                user.display_name = member.display_name
            return user
    except IntegrityError:
        existing = identity.find_user_by_service_identity(
            session, service=issuer, service_id=member.subject,
        )
        if existing is None:
            raise
        return existing


def _resolve_assignee(
    session: Session, task: WorkItemModel, actor: UserModel, body: dict[str, Any]
) -> UserModel:
    group_key, username, subject = (body.get(key) for key in ("group", "username", "subject"))
    if any(not isinstance(value, str) or not value.strip() for value in (group_key, username, subject)):
        raise ApiError("invalid_assignee", "Select a group and a user", 400)
    try:
        directory, tenant_ref, groups, original = _directory_groups(session, task, actor)
        selected = None if group_key == _TENANT_MEMBERS else _directory_group(groups, group_key)
        if selected is None and not can_reassign_any_task(session, actor, task.m8f_tenant_id):
            raise ApiError("forbidden", "That group is unavailable for this task", 403)
        member = directory.get_member(username=username, tenant_ref=tenant_ref)
        if not member.enabled or member.subject != subject or (
            selected is not None and not any(
                group_member.subject == subject and group_member.enabled
                for group_member in directory.list_group_members(selected)
            )
        ):
            raise ApiError("invalid_assignee", "That user is no longer active in this group", 403)
        original_members = (
            directory.list_group_members(original) if original is not None else []
        )
        in_original = any(
            group_member.subject == subject and group_member.enabled
            for group_member in original_members
        )
        if not can_reassign_any_task(session, actor, task.m8f_tenant_id) and not any(
            group_member.subject == actor.service_id and group_member.enabled
            for group_member in original_members
        ):
            raise ApiError("forbidden", "Reassignment requires current task-group membership", 403)
        issuer = get_auth_provider().default_issuer_claim()
        if not issuer:
            raise ProviderUnavailable("Identity issuer is unavailable")
    except UserNotFound as exc:
        raise ApiError("invalid_assignee", "That user is no longer active in this group", 403) from exc
    except ProviderUnavailable as exc:
        raise ApiError("directory_unavailable", "The tenant directory is unavailable", 503) from exc
    assignee = _ensure_user(session, member, issuer)
    if in_original and original is not None:
        identity.sync_lane_groups(
            session, user=assignee, tenant_id=task.m8f_tenant_id,
            lane_group_identifiers=[original.identifier],
        )
    elif task.lane_assignment_id is not None:
        identity.remove_lane_membership(session, user_id=assignee.id, group_id=task.lane_assignment_id)
    return assignee


def _verify_takeover_group(session: Session, task: WorkItemModel, actor: UserModel) -> None:
    if actor_is_super_admin(actor):
        return
    try:
        directory, _, _, group = _directory_groups(session, task, actor)
        eligible = group is not None and any(
            member.subject == actor.service_id and member.enabled
            for member in directory.list_group_members(group)
        )
    except ProviderUnavailable as exc:
        raise ApiError("directory_unavailable", "The tenant directory is unavailable", 503) from exc
    if not eligible:
        raise ApiError("permission_denied", "Takeover requires membership in the task's reviewer group", 403)


def run_assignment(
    session: Session, *, task: WorkItemModel, actor: UserModel, action: str, body: dict[str, Any]
) -> WorkItemModel:
    from m8flow_backend.workflow import _reject_task_write_if_instance_suspended

    tenant_id = task.m8f_tenant_id
    args = {"tenant_id": tenant_id, "work_item_id": task.id, "user_id": actor.id}
    verified_ids = (actor.id,) if actor_is_super_admin(actor) else ()
    try:
        _reject_task_write_if_instance_suspended(session, tenant_id=tenant_id, work_item_id=task.id, action=action)
        if action == "reassign":
            assignee = _resolve_assignee(session, task, actor, body)
            verified_ids += (assignee.id,)
            command = api.ReassignTaskCommand(**args, assignee_id=assignee.id, comment=body.get("comment"))
        elif action == "unclaim":
            if task.actual_owner_id != actor.id:
                _verify_takeover_group(session, task, actor)
            command = api.UnclaimTaskCommand(**args)
        elif action == "take-over":
            _verify_takeover_group(session, task, actor)
            command = api.TakeOverTaskCommand(**args)
        elif action == "claim":
            command = api.ClaimTaskCommand(**args)
        else:
            raise ApiError("invalid_task_action", "Unknown task assignment action", 400)
        with api.verified_tenant_members_scope(tenant_id, verified_ids):
            return api.execute_command(session, command)
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc
