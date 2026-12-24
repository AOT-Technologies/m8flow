# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import NamedTuple

from sqlalchemy import exists, select, true, false
from sqlalchemy.orm import Session, joinedload

from m8flow_core import api
from m8flow_backend.api_versions import strip_api_version_prefix
from m8flow_core.models.permission_assignment import PermissionAssignmentModel
from m8flow_core.models.principal import PrincipalModel
from m8flow_core.models.user import UserModel
from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel
from m8flow_core.models.work_item import WorkItemModel
from m8flow_backend.errors import ApiError
from m8flow_backend.integrations.auth.base.roles import SUPER_ADMIN_ROLE
from m8flow_backend.auth.canonicalize import current_tenant_id_or_none, current_tenant_identifiers, request_memo
from m8flow_backend.observability.log_sanitize import sanitize_log_value

# m8flow.yml permission URIs are version-neutral (`/tasks`, not
# a versioned `/tasks` route). Normalize every supported URL version to that same resource
# path before evaluating a tenant grant.
# GET here is tenant-wide instance read: instance_initiator_scope
# tests it, and the editor role-name fallback must never stand in for it.
_TENANT_WIDE_INSTANCE_READ_PATH = "/process-instances"


# Core authorizes process lifecycle commands with the explicit ``execute``
# permission. Keep that distinct from ``create``: creating an instance must
# not imply that a user can suspend, resume, retry, terminate, or cancel one.
_LIFECYCLE_COMMAND_KEYS = frozenset(
    {"process.suspend", "process.resume", "process.retry", "process.terminate", "process.cancel"}
)
_PROCESS_START_COMMAND = "process.start"
MESSAGE_CORRELATION_PATH = "/m8flow/messages/correlate"
# Read-only inbox queries sent as POST bodies; they reuse the inbox read grant.
_TASK_REVIEW_READ_POSTS = frozenset(
    {"/m8flow/task-review-access/search", "/m8flow/task-review-access/count"}
)
_TASK_COMMAND_KEYS = frozenset({"task.claim", "task.complete", "task.unclaim", "task.reassign"})
_TASK_TENANT_COMMAND_KEYS = frozenset({"task.override", "task.reassign_cross_group", "task.reassign_any", "task.reassign_group"})
_TASK_REVIEW_PREFIX = "/m8flow/task-review-access"
_TASK_REVIEW_ACTION = re.compile(
    rf"{_TASK_REVIEW_PREFIX}/([0-9]+)/(claim|unclaim|reassign|take-over|assignees|submit-claimed)"
)
# Lifecycle routes are POSTs that authorize as ``execute`` on the instance. Map
# their paths the same way here, or permissions-check reads POST as ``create`` and
# the submitter's start grant (create /process-instances*) reports them allowed.
# ``allow_uri`` removes supported API prefixes before this route mapping, so
# this matcher operates only on canonical resource paths. Keeping versions out
# of the pattern also prevents unsupported prefixes from being treated as API
# aliases by permission checks.
_LIFECYCLE_ROUTE = re.compile(
    r"(/process-instances/[^/]+)/(?:suspend|resume|terminate|cancel|retry)/?"
)
_PROCESS_MODEL_VERSION_ROUTE = re.compile(
    r"/m8flow/process-models/([^/]+)/(versions|publish|working-version|start)"
)
LOGGER = logging.getLogger(__name__)


def _host_yaml_decision(
    session: Session,
    user: UserModel,
    *,
    permission: str,
    resource_type: str,
    resource_id: object,
    path_prefix: str | None = None,
    command: str | None = None,
    allow_legacy_commandless: bool = False,
) -> api.AuthorizationDecision | None:
    """Translate a core resource into the route-shaped host YAML grant.

    Core commands use typed resource pairs, while the host policy intentionally
    grants some operations against route-shaped tenant targets. Keeping the
    translation here makes the security-boundary rules explicit and prevents
    command branches from drifting apart.
    """
    translated_id = _normalize_route_resource_id(resource_id, path_prefix)
    if _resource_permitted(
        session,
        user,
        permission,
        resource_type,
        translated_id,
        command=command,
        allow_legacy_commandless=allow_legacy_commandless,
    ):
        return api.AuthorizationDecision(allowed=True, reason="host_yaml")
    return None


def _normalize_route_resource_id(resource_id: object, path_prefix: str | None) -> str:
    """Translate a typed core identifier into the host YAML route shape.

    Core normally supplies an integer or UUID for ``resource_id``. During
    rolling upgrades, callers may instead provide an already formatted route,
    a route without its leading slash, or a full versioned API path. Accept
    those equivalent representations without changing direct typed-resource
    matching or broadening the route prefix beyond the caller's explicit
    ``path_prefix``.
    """
    translated_id = str(resource_id).strip()
    if path_prefix is None:
        return translated_id

    normalized_prefix = path_prefix if path_prefix.startswith("/") else f"/{path_prefix}"
    if not normalized_prefix.endswith("/"):
        normalized_prefix += "/"
    translated_id = _without_api_path_prefix(translated_id)
    prefix_without_leading_slash = normalized_prefix.lstrip("/")
    if translated_id.startswith(prefix_without_leading_slash):
        translated_id = f"/{translated_id}"
    if not translated_id.startswith(normalized_prefix):
        translated_id = f"{normalized_prefix}{translated_id.lstrip('/')}"
    return translated_id


class HostAuthorizationPolicy:
    def authorize(self, session: Session, request: api.AuthorizationRequest) -> api.AuthorizationDecision:
        if request.command_key in _TASK_TENANT_COMMAND_KEYS:
            user = session.get(UserModel, request.actor_user_id)
            allowed = bool(
                user is not None
                and request.resource_type == "tenant"
                and request.resource_id == request.tenant_id == current_tenant_id_or_none()
                and (
                    actor_is_super_admin(user) if request.command_key == "task.reassign_cross_group"
                    else _has_tenant_task_grant(session, user, request.tenant_id, request.command_key)
                )
            )
            return api.AuthorizationDecision(allowed=allowed)
        if request.command_key == "task.reassign" and request.tenant_id != current_tenant_id_or_none():
            return api.AuthorizationDecision(allowed=False, reason="task_reassignment_requires_active_tenant")
        if _actor_is_super_admin(session, request.actor_user_id):
            return api.AuthorizationDecision(allowed=True, reason=SUPER_ADMIN_ROLE)
        user = session.get(UserModel, request.actor_user_id)
        if user is None:
            return api.DatabaseAuthorizationPolicy().authorize(session, request)
        if request.command_key == "message.correlate":
            if (
                request.permission == "execute"
                and request.resource_type == "tenant"
                and request.resource_id == request.tenant_id
            ):
                decision = _host_yaml_decision(
                    session,
                    user,
                    permission="execute",
                    resource_type="tenant",
                    resource_id=MESSAGE_CORRELATION_PATH,
                    command=request.command_key,
                )
                if decision is not None:
                    return decision
            return api.AuthorizationDecision(allowed=False, reason="message_correlation_requires_execute")
        if request.command_key == "process_definition.import":
            decision = _host_yaml_decision(
                session,
                user,
                permission="create",
                resource_type="process_definition",
                resource_id=request.resource_id,
            )
            if decision is not None:
                return decision
        if request.command_key == _PROCESS_START_COMMAND:
            # Core authorizes this command against a concrete process_model
            # resource, while host YAML grants start at /process-models/%.
            decision = _host_yaml_decision(
                session,
                user,
                permission="start",
                resource_type="tenant",
                resource_id=request.resource_id,
                path_prefix="/process-models/",
            )
            if decision is not None:
                return decision
            # Before command-aware target identity, the host's start grant was
            # sometimes stored as a commandless tenant route. Keep this
            # narrowly scoped fallback while existing tenants are reseeded:
            # only process-start's `start` action and process-model route can
            # use it, never an arbitrary commandless target.
            legacy_decision = _host_yaml_decision(
                session,
                user,
                permission="start",
                resource_type="tenant",
                resource_id=request.resource_id,
                path_prefix="/process-models/",
                command=_PROCESS_START_COMMAND,
                allow_legacy_commandless=True,
            )
            if legacy_decision is not None:
                return api.AuthorizationDecision(allowed=True, reason="host_yaml_legacy")
        if request.command_key in _TASK_COMMAND_KEYS:
            decision = _task_command_decision(session, user, request)
            if decision is not None:
                return decision
        if request.command_key in _LIFECYCLE_COMMAND_KEYS:
            resource_type = str(getattr(request.resource_type, "value", request.resource_type))
            permission = str(getattr(request.permission, "value", request.permission))
            if permission != "execute":
                return api.AuthorizationDecision(allowed=False, reason="lifecycle_requires_execute")
            direct_decision = _host_yaml_decision(
                session,
                user,
                permission=permission,
                resource_type=resource_type,
                resource_id=request.resource_id,
                command=request.command_key,
            )
            if direct_decision is not None:
                return direct_decision
            # Host YAML grants lifecycle operations on route-shaped instance
            # paths, while core authorizes against an explicit process-instance
            # resource pair.
            route_decision = _host_yaml_decision(
                session,
                user,
                permission=permission,
                resource_type="tenant",
                resource_id=request.resource_id,
                path_prefix="/process-instances/",
                command=request.command_key,
            )
            if route_decision is not None:
                return route_decision
            legacy_direct = _host_yaml_decision(
                session,
                user,
                permission="create",
                resource_type=resource_type,
                resource_id=request.resource_id,
                command=request.command_key,
            )
            legacy_route = _host_yaml_decision(
                session,
                user,
                permission="create",
                resource_type="tenant",
                resource_id=request.resource_id,
                path_prefix="/process-instances/",
                command=request.command_key,
            )
            if legacy_direct is not None or legacy_route is not None:
                return api.AuthorizationDecision(
                    allowed=False,
                    reason="lifecycle_permissions_migration_required",
                )
        default = api.DatabaseAuthorizationPolicy()
        return default.authorize(session, request)


# Paths whose routes gate with ``group_fallback=False`` as policy, not per call site:
# secrets and named configuration values have explicit grants; NATS monitoring is split by endpoint, NATS API
# keys are tenant-admin only, MCP Tools runs arbitrary tools as the caller, and Celery
# monitoring shows every tenant's worker state and task history. The tenant-admin/editor
# group fallback would re-open these to every tenant role.
# Applied inside ``allow_uri`` so permission checks agree with route authorization.
_NO_GROUP_FALLBACK_PREFIXES = (
    "/secrets",
    "/m8flow/named-values",
    "/m8flow/connector-profiles",
    "/m8flow/nats/",
    "/m8flow/nats-tokens",
    "/m8flow/task-review-access",
    "/m8flow/mcp-tools",
    "/m8flow/tenant-management",
    "/m8flow/celery/",
    MESSAGE_CORRELATION_PATH,
    # Template admin (private templates, deleting others' templates, restore) is
    # tenant-admin only; the editor fallback would make every editor an admin.
    "/m8flow/admin/templates",
)


def _without_api_path_prefix(path: str) -> str:
    return strip_api_version_prefix(path)


def _normalize_authorization_path(path: str) -> str:
    """Normalize API prefixes and public Task Review paths to RBAC targets.

    The Task Review alias is prefix-based so concrete IDs and permission-check
    placeholders use the same target. Trailing slashes are ignored on both
    public and canonical Task Review paths.
    """
    # Proxies may collapse repeated slashes before routing. Apply the same
    # normalization before removing the version prefix and selecting an action.
    path = _without_api_path_prefix(re.sub(r"/+", "/", path))
    public_prefix = "/m8flow/task-review"
    target_prefix = "/m8flow/task-review-access"
    normalized = path.rstrip("/") or "/"
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    if normalized == public_prefix or normalized.startswith(public_prefix + "/"):
        return target_prefix + normalized[len(public_prefix):]
    if normalized == target_prefix or normalized.startswith(target_prefix + "/"):
        return normalized
    return normalized


def _decode_version_model_id(encoded_model_id: str) -> str | None:
    from m8flow_backend.catalog import process_model_identifier_from_path_param

    try:
        model_id = process_model_identifier_from_path_param(encoded_model_id)
    except ApiError:
        return None
    if any(segment in {"", ".", ".."} for segment in model_id.split("/")):
        return None
    return model_id


def _process_model_version_permission(action: str, path: str) -> tuple[str, str]:
    match = _PROCESS_MODEL_VERSION_ROUTE.fullmatch(path)
    if match is None:
        return action, path
    encoded_model_id, operation = match.groups()
    model_id = _decode_version_model_id(encoded_model_id)
    if model_id is None:
        return action, path
    if action == "read" and operation == "versions":
        return action, f"/process-model-files/{model_id}"
    if (action, operation) in {("create", "publish"), ("update", "working-version")}:
        return "update", "/process-models"
    if action == "create" and operation == "start":
        return action, "/process-instances"
    return action, path


def check_uri_permission(user: UserModel, method: str, path: str, *, session: Session) -> bool:
    """Include the dispatcher grant when checking a model-specific Start action."""
    if not allow_uri(user, method, path, session=session):
        return False
    normalized_path = _normalize_authorization_path(path)
    task_match = re.fullmatch(
        r"/(?:tasks|m8flow/task-review-access)/([0-9]+)(?:/(claim|complete|submit))?",
        normalized_path,
    )
    if task_match:
        if method == "GET" and actor_is_super_admin(user):
            return True
        tenant_id = current_tenant_id_or_none()
        task = session.scalar(select(WorkItemModel).where(
            WorkItemModel.id == int(task_match.group(1)),
            WorkItemModel.m8f_tenant_id == tenant_id,
        ))
        if task is None:
            return False
        operation = task_match.group(2)
        if method == "GET" and operation is None and normalized_path.startswith(_TASK_REVIEW_PREFIX):
            if can_reassign_task(session, user, task):
                return True
        eligible = bool(session.scalar(select(exists().where(
            WorkItemModel.id == task.id,
            WorkItemModel.m8f_tenant_id == tenant_id,
            api.task_candidate_condition(user.id),
        ))))
        if not eligible:
            return False
        if operation == "claim":
            return not task.completed and _allows_task_command(session, user, task, "task.claim")
        if operation in {"complete", "submit"}:
            return not task.completed and _allows_task_command(session, user, task, "task.complete")
        return True
    if method != "POST":
        return True
    match = _PROCESS_MODEL_VERSION_ROUTE.fullmatch(_normalize_authorization_path(path))
    if match is None or match.group(2) != "start":
        return True
    model_id = _decode_version_model_id(match.group(1))
    if model_id is None:
        return False
    if actor_is_super_admin(user):
        return True

    from m8flow_backend.auth import require_tenant_id

    try:
        tenant_id = require_tenant_id(user)
    except ApiError:
        return False
    return can_start_process_model(session, tenant_id=tenant_id, user_id=user.id, model_id=model_id)


def can_start_process_model(session: Session, *, tenant_id: str, user_id: int, model_id: str) -> bool:
    """Evaluate the concrete process.start grant used by the Core dispatcher."""
    return HostAuthorizationPolicy().authorize(session, api.AuthorizationRequest(
        tenant_id=tenant_id,
        actor_user_id=user_id,
        command_key=_PROCESS_START_COMMAND,
        permission="start",
        resource_type="process_model",
        resource_id=model_id,
    )).allowed


def allow_uri(
    user: UserModel,
    method: str,
    path: str,
    *,
    session: Session | None = None,
    group_fallback: bool = True,
    allow_claim_conflict: bool = False,
) -> bool:
    if user is None:
        return False
    path = _normalize_authorization_path(path)
    # Home's personal task panel is intentionally opt-in by an explicit
    # tenant grant. Do not let the global super-admin shortcut (or group
    # fallback) expose an individual task queue on Home.
    if path == "/m8flow/home-task-count":
        db_session = session
        if db_session is None:
            from flask import g, has_app_context

            if has_app_context():
                db_session = getattr(g, "db_session", None)
        if db_session is None:
            # This permission is grant-backed and deliberately has no role
            # fallback. Outside a request, there is no DB grant context to
            # consult, so fail closed without touching Flask's LocalProxy.
            LOGGER.warning(
                "Failing closed for %s %s permission check: no database session is available",
                sanitize_log_value(method),
                sanitize_log_value(path),
            )
            return False
        return _resource_permitted(
            db_session, user, _method_to_action(method), "tenant", path
        )
    action = _method_to_action(method)
    if path in _TASK_REVIEW_READ_POSTS and action == "create":
        action, path = "read", "/m8flow/task-review-access"
    if path == MESSAGE_CORRELATION_PATH and action == "create":
        action = "execute"
    action, path = _process_model_version_permission(action, path)
    lifecycle_route = _LIFECYCLE_ROUTE.fullmatch(path)
    if lifecycle_route:
        target = lifecycle_route.group(1)
        target = target if target.startswith("/") else f"/{target}"
        if action == "create":
            action, path = "execute", target
        elif action == "execute":
            path = target
    task_review_segments = path.strip("/").split("/")
    if (
        action == "create"
        and len(task_review_segments) == 4
        and task_review_segments[:2] == ["m8flow", "task-review-access"]
        and task_review_segments[2]
        and task_review_segments[3] == "submit"
        and actor_is_super_admin(user)
    ):
        # Super-admins may inspect Task Review across tenants, but submission
        # is a reviewer/tenant role action. Keep permissions-check and route
        # authorization aligned instead of applying the global shortcut here.
        return False
    if (
        action in {"create", "update", "delete"}
        and path.startswith("/m8flow/nats-tokens")
        and actor_is_super_admin(user)
    ):
        # Super-admins may list a tenant's API keys, but minting and revoking
        # them is tenant-admin only (manage-nats-tokens). Skip the global shortcut.
        return False
    task_review_action = _TASK_REVIEW_ACTION.fullmatch(path)
    if task_review_action:
        return _allow_task_review_action(
            session, user, action, int(task_review_action.group(1)), task_review_action.group(2),
            allow_claim_conflict=allow_claim_conflict,
        )
    if actor_is_super_admin(user):
        return True
    if path.startswith(_NO_GROUP_FALLBACK_PREFIXES):
        group_fallback = False
    # A role's permissions can remain materialized in the database after a
    # YAML grant is removed. Keep read-only roles from inheriting stale catalog
    # write grants while the database is being reconciled.
    if action in {"create", "update", "delete"} and path.startswith("/process-models"):
        tenant_ids = current_tenant_identifiers()
        roles = {
            identifier.rsplit(":", 1)[-1]
            for group in getattr(user, "groups", []) or []
            for identifier in [getattr(group, "identifier", "") or ""]
            if ":" not in identifier or identifier.rsplit(":", 1)[0] in tenant_ids
        }
        if roles & {"viewer", "submitter"}:
            return False
    db_session = session
    if db_session is None:
        from flask import g

        db_session = getattr(g, "db_session", None)
    if db_session is None:
        return group_fallback and _group_identifier_fallback(user, path, action)
    if action == "read" and (
        path == _TASK_REVIEW_PREFIX or re.fullmatch(rf"{_TASK_REVIEW_PREFIX}/[0-9]+", path)
    ):
        tenant_id = current_tenant_id_or_none()
        if tenant_id is not None:
            if _resource_permission_decision(db_session, user, action, "tenant", path) is False:
                return False
            item_id = int(path.rsplit("/", 1)[-1]) if path != _TASK_REVIEW_PREFIX else None
            if _owns_review_task(db_session, user.id, tenant_id, item_id):
                return True
            if item_id is None:
                if can_manage_task_assignments(db_session, user, tenant_id):
                    return True
            else:
                task = db_session.scalar(select(WorkItemModel).where(
                    WorkItemModel.id == item_id, WorkItemModel.m8f_tenant_id == tenant_id,
                ))
                if task is not None and can_reassign_task(db_session, user, task):
                    return True
    if _resource_permitted(db_session, user, action, "tenant", path):
        return True
    if not group_fallback:
        return False
    return _group_identifier_fallback(user, path, action)


def can_override_tasks(session: Session, user: UserModel, tenant_id: str) -> bool:
    """Whether ``user`` may assign unclaimed tasks or act on others' claims.

    Super-admin, or the selected tenant's ``task.override`` grant (tenant-admin
    via m8flow.yml). Always scoped to the selected tenant.
    """
    return _has_tenant_task_grant(session, user, tenant_id, "task.override")


def _has_tenant_task_grant(session: Session, user: UserModel, tenant_id: str, command: str) -> bool:
    if tenant_id != current_tenant_id_or_none():
        return False
    if actor_is_super_admin(user):
        return True
    request = api.AuthorizationRequest(
        tenant_id=tenant_id, actor_user_id=user.id, command_key=command,
        permission="execute", resource_type="tenant", resource_id=tenant_id,
    )
    return not _task_command_is_denied(session, user, request) and _resource_permitted(
        session, user, "execute", "tenant", tenant_id, command=command,
    )


def can_reassign_any_task(session: Session, user: UserModel, tenant_id: str) -> bool:
    return _has_tenant_task_grant(session, user, tenant_id, "task.reassign_any")


def can_manage_task_assignments(session: Session, user: UserModel, tenant_id: str) -> bool:
    return can_reassign_any_task(session, user, tenant_id) or _has_tenant_task_grant(
        session, user, tenant_id, "task.reassign_group",
    )


def task_management_scope(session: Session, user: UserModel, tenant_id: str):
    if can_reassign_any_task(session, user, tenant_id):
        return true()
    if _has_tenant_task_grant(session, user, tenant_id, "task.reassign_group"):
        return exists().where(
            UserGroupAssignmentModel.group_id == WorkItemModel.lane_assignment_id,
            UserGroupAssignmentModel.user_id == user.id,
        )
    return false()


def can_reassign_task(session: Session, user: UserModel, task: WorkItemModel) -> bool:
    return not task.completed and bool(session.scalar(select(exists().where(
        WorkItemModel.id == task.id,
        WorkItemModel.m8f_tenant_id == task.m8f_tenant_id,
        task_management_scope(session, user, task.m8f_tenant_id),
    ))))


def _task_command_is_denied(session: Session, user: UserModel, request: api.AuthorizationRequest) -> bool:
    permission = str(getattr(request.permission, "value", request.permission))
    resource_type = str(getattr(request.resource_type, "value", request.resource_type))
    return any(
        grant.grant_type == "deny"
        and grant.permission in {permission, "all"}
        and grant.command in {None, request.command_key}
        and (
            grant.resource_type == "tenant" and grant.resource_id in {None, request.tenant_id}
            or grant.resource_type == resource_type and grant.resource_id in {None, request.resource_id}
        )
        for grant in _user_grants(session, user)
    )


def _task_command_decision(
    session: Session, user: UserModel, request: api.AuthorizationRequest
) -> api.AuthorizationDecision | None:
    permission = str(getattr(request.permission, "value", request.permission))
    route = _normalize_route_resource_id(request.resource_id, "/tasks/")
    route_decision = _resource_permission_decision(
        session, user, permission, "tenant", route,
    )
    if route_decision is False or _task_command_is_denied(session, user, request):
        return api.AuthorizationDecision(allowed=False, reason="task_permission_denied")
    if request.command_key == "task.reassign":
        work_item_id = (request.metadata or {}).get("work_item_id")
        task = session.scalar(select(WorkItemModel).where(
            WorkItemModel.m8f_tenant_id == request.tenant_id,
            WorkItemModel.id == work_item_id,
        ))
        return api.AuthorizationDecision(allowed=task is not None and can_reassign_task(session, user, task))
    if (
        request.tenant_id == current_tenant_id_or_none()
        and (request.metadata or {}).get("actual_owner_id") == user.id
    ):
        return api.AuthorizationDecision(allowed=True, reason="current_task_owner")
    if route_decision:
        return api.AuthorizationDecision(allowed=True, reason="host_yaml")
    return None


def _allows_task_command(
    session: Session, user: UserModel, task: WorkItemModel, command: str
) -> bool:
    return HostAuthorizationPolicy().authorize(
        session,
        api.AuthorizationRequest(
            tenant_id=task.m8f_tenant_id, actor_user_id=user.id, command_key=command,
            permission="execute", resource_type="task", resource_id=task.task_guid or str(task.id),
            metadata={"actual_owner_id": task.actual_owner_id, "work_item_id": task.id},
        ),
    ).allowed


def _owns_review_task(session: Session, user_id: int, tenant_id: str, item_id: int | None) -> bool:
    stmt = select(WorkItemModel.id).where(
        WorkItemModel.m8f_tenant_id == tenant_id,
        WorkItemModel.actual_owner_id == user_id,
        api.task_candidate_condition(user_id),
    )
    if item_id is None:
        stmt = stmt.where(WorkItemModel.completed.is_(False))
    else:
        stmt = stmt.where(WorkItemModel.id == item_id)
    return session.scalar(stmt.limit(1)) is not None


def _can_override_claim(session: Session, user: UserModel, task: WorkItemModel, tenant_id: str) -> bool:
    """Take over or return another user's claim: ``task.override`` plus lane membership."""
    if not can_override_tasks(session, user, tenant_id):
        return False
    return actor_is_super_admin(user) or (
        task.lane_assignment_id is not None and bool(session.scalar(select(exists().where(
            UserGroupAssignmentModel.group_id == task.lane_assignment_id,
            UserGroupAssignmentModel.user_id == user.id,
        ))))
    )


def _allow_task_review_action(
    session: Session | None, user: UserModel, method_action: str, item_id: int, action: str,
    *, allow_claim_conflict: bool = False,
) -> bool:
    from flask import g, has_app_context

    if session is None and has_app_context():
        session = getattr(g, "db_session", None)
    tenant_id = current_tenant_id_or_none()
    if session is None or tenant_id is None or method_action != ("read" if action == "assignees" else "create"):
        return False
    task = session.scalar(select(WorkItemModel).where(
        WorkItemModel.id == item_id, WorkItemModel.m8f_tenant_id == tenant_id,
    ))
    if task is None or task.completed:
        return False
    if not actor_is_super_admin(user) and _resource_permission_decision(
        session, user, method_action, "tenant", f"{_TASK_REVIEW_PREFIX}/{item_id}/{action}",
    ) is False:
        return False
    owner_id = task.actual_owner_id
    if action == "claim":
        # The action endpoint lets eligible competing claimants reach the
        # core's authoritative conflict check. Capability checks hide Claim.
        return (owner_id is None or (allow_claim_conflict and owner_id != user.id)) and _resource_permitted(
            session, user, "create", "tenant", f"{_TASK_REVIEW_PREFIX}/{item_id}/submit"
        ) and _allows_task_command(session, user, task, "task.claim") and bool(session.scalar(select(exists().where(
            WorkItemModel.m8f_tenant_id == tenant_id,
            WorkItemModel.id == item_id,
            api.task_candidate_condition(user.id),
        ))))
    if action in {"reassign", "assignees"}:
        return (
            owner_id != user.id
            and can_reassign_task(session, user, task)
            and _allows_task_command(session, user, task, "task.reassign")
        )
    if owner_id is None:
        return False
    if action == "unclaim":
        # The owner releases; an override holder returns another's claim to the queue.
        if owner_id == user.id:
            return _allows_task_command(session, user, task, "task.unclaim")
        return _can_override_claim(session, user, task, tenant_id)
    if action == "take-over":
        return owner_id != user.id and _can_override_claim(session, user, task, tenant_id)
    if owner_id == user.id:
        return bool(session.scalar(select(exists().where(
            WorkItemModel.id == item_id,
            WorkItemModel.m8f_tenant_id == tenant_id,
            api.task_candidate_condition(user.id),
        )))) and _allows_task_command(session, user, task, "task.complete")
    return False  # Non-owners take over first.


def user_has_permission(
    user: UserModel,
    permission: str,
    path: str,
    *,
    session: Session | None = None,
    group_fallback: bool = True,
) -> bool:
    return allow_uri(user, permission, path, session=session, group_fallback=group_fallback)


def instance_initiator_scope(user: UserModel, *, session: Session | None = None) -> int | None:
    """The initiator a caller's process-instance reads are narrowed to.

    None when the caller holds tenant-wide instance read (``GET /process-instances``);
    otherwise ``user.id``, so they see only instances they started. Instance routes
    gate on ``/process-instances/for-me``, which both grants satisfy, then pass this
    as the initiator filter. Run metrics are tenant-wide, so routes omit them unless
    this is None.
    """
    if allow_uri(user, "GET", _TENANT_WIDE_INSTANCE_READ_PATH, session=session):
        return None
    return user.id


def database_permission(user: UserModel, method: str, path: str, *, session: Session) -> bool:
    """Check only materialized RBAC assignments for a user and request.

    Unlike ``allow_uri``, this deliberately does not apply the super-admin
    shortcut, process write guard, or group-identifier fallback. It is used
    for capability responses that must reflect the permission tables exactly.
    """
    if user is None:
        return False
    return _resource_permitted(
        session,
        user,
        _method_to_action(method),
        "tenant",
        _without_api_path_prefix(path),
    )


def require_authorized_user(action: str, *, forbidden_message: str, path: str | None = None) -> UserModel:
    from flask import g, request as flask_request

    from m8flow_backend.auth import require_current_user

    user = require_current_user()
    request_path = path or flask_request.path
    session = getattr(g, "db_session", None)
    if allow_uri(user, action if action in {"GET", "POST", "PUT", "DELETE"} else "GET", request_path, session=session):
        return user
    if _group_identifier_fallback(user, request_path, action):
        return user
    raise ApiError("permission_denied", forbidden_message, 403)


def install_default_policy() -> None:
    api.set_default_authorization_policy_factory(HostAuthorizationPolicy)


def _verified_claims_for_request():
    from m8flow_backend.integrations.auth.base.models import VerifiedClaims

    try:
        from flask import g

        claims = getattr(g, "verified_claims", None)
    except Exception:
        return None
    return claims if isinstance(claims, VerifiedClaims) else None


def _actor_matches_verified_claims(user: UserModel) -> bool:
    claims = _verified_claims_for_request()
    if claims is None:
        return False
    if user.service_id and claims.subject and str(user.service_id) == str(claims.subject):
        return True
    return bool(user.username and claims.username and user.username == claims.username)


def _verified_claims_grant_super_admin_to(user: UserModel) -> bool:
    claims = _verified_claims_for_request()
    return claims is not None and _actor_matches_verified_claims(user) and SUPER_ADMIN_ROLE in claims.roles


def actor_is_super_admin(user: UserModel | None) -> bool:
    """The one super-admin check every caller should use: a live "super-admin"
    group membership, or (before local group sync has persisted it) a verified
    JWT role claim bound to this specific user. Formerly reimplemented ad hoc
    in home_controller, template_authorization_service, and
    tenant_management_authorization -- see architecture review finding C1.
    The zero-arg request-context wrapper is `auth.is_super_admin_request`
    (`auth/bind.py`), which delegates here."""
    if user is None:
        return False
    if any(getattr(group, "identifier", None) == SUPER_ADMIN_ROLE for group in user.groups):
        return True
    return _verified_claims_grant_super_admin_to(user)


def _actor_is_super_admin(session: Session, user_id: int) -> bool:
    return actor_is_super_admin(session.get(UserModel, user_id))


# HTTP methods, matched case-insensitively.
_HTTP_METHOD_ACTIONS = {
    "GET": "read",
    "HEAD": "read",
    "OPTIONS": "read",
    "POST": "create",
    "PUT": "update",
    "PATCH": "update",
    "DELETE": "delete",
}
# Permission actions that routes pass by name: the action vocabulary of
# config/permissions/m8flow.yml, also matched case-insensitively.
_ACTION_NAMES = frozenset({"read", "create", "update", "delete", "start", "execute"})
# No grant names this action, so a method or action outside the two lists above is
# denied. It must never fall back to "read": a mistyped write would then pass a read check.
_UNKNOWN_ACTION = "unknown"


def _method_to_action(method: str) -> str:
    text = str(method or "").strip()
    if text.upper() in _HTTP_METHOD_ACTIONS:
        return _HTTP_METHOD_ACTIONS[text.upper()]
    if text.lower() in _ACTION_NAMES:
        return text.lower()
    # The value can come from a request (permissions-check): escape line breaks and cap
    # its length, so it can neither forge nor flood a log line.
    shown = text[:64].replace("\r", "\\r").replace("\n", "\\n")
    LOGGER.warning("Denying a permission check for unknown method or action '%s'", shown)
    return _UNKNOWN_ACTION


def _active_tenant_groups(user: UserModel) -> list:
    """The user's groups that count in the active tenant: global ones plus that tenant's.

    A multi-org user's role in one organization must not grant anything in another.
    Without an active tenant every group still counts, as before.
    """
    groups = list(getattr(user, "groups", None) or [])
    tenant_ids = current_tenant_identifiers()
    if not tenant_ids:
        return groups

    def counts(identifier: str) -> bool:
        return ":" not in identifier or identifier.partition(":")[0] in tenant_ids

    return [group for group in groups if counts(getattr(group, "identifier", "") or "")]


class _Grant(NamedTuple):
    """One permission assignment and its target, detached from the ORM so a
    mid-request commit (which expires ORM rows) cannot trigger per-row reloads."""

    permission: str
    grant_type: str
    target_id: int | None
    command: str | None
    resource_type: str | None
    resource_id: str | None
    uri: str | None


def _user_grants(session: Session, user: UserModel) -> tuple[_Grant, ...]:
    """The user's and their active-tenant groups' grants, loaded once per request.

    Keyed by session, user and active group ids: a tenant switch or a group sync
    changes the key, and any flush drops the memo (``request_memo``).
    """
    groups = _active_tenant_groups(user)
    memo = request_memo("grants", session)
    key = None
    if memo is not None:
        key = (id(session), user.id, tuple(sorted(group.id for group in groups)))
        if key in memo:
            return memo[key]
    principal_ids = [user.principal.id] if user.principal is not None else []
    group_ids = [group.id for group in groups]
    if group_ids:
        group_principals = session.scalars(
            select(PrincipalModel).where(PrincipalModel.group_id.in_(group_ids))
        ).all()
        principal_ids.extend(p.id for p in group_principals)
    grants: tuple[_Grant, ...] = ()
    if principal_ids:
        assignments = (
            session.scalars(
                select(PermissionAssignmentModel)
                .options(joinedload(PermissionAssignmentModel.permission_target))
                .where(PermissionAssignmentModel.principal_id.in_(principal_ids))
            )
            .unique()
            .all()
        )
        grants = tuple(
            _Grant(
                permission=assignment.permission,
                grant_type=assignment.grant_type,
                target_id=getattr(target, "id", None),
                command=getattr(target, "command", None),
                resource_type=_target_type(target.resource_type),
                resource_id=target.resource_id,
                uri=getattr(target, "uri", None),
            )
            for assignment in assignments
            if (target := assignment.permission_target) is not None
        )
    if memo is not None:
        memo[key] = grants
    return grants


def _target_type(value: object) -> str | None:
    value = getattr(value, "value", value)
    return str(value).strip() if value is not None else None


def _resource_permitted(
    session: Session,
    user: UserModel,
    action: str,
    resource_type: str,
    resource_id: str,
    command: str | None = None,
    allow_legacy_commandless: bool = False,
) -> bool:
    return _resource_permission_decision(
        session, user, action, resource_type, resource_id,
        command=command, allow_legacy_commandless=allow_legacy_commandless,
    ) is True


def _resource_permission_decision(
    session: Session,
    user: UserModel,
    action: str,
    resource_type: str,
    resource_id: str,
    command: str | None = None,
    allow_legacy_commandless: bool = False,
) -> bool | None:
    permitted = None
    for target in _user_grants(session, user):
        if command is not None and target.command != command and not (
            allow_legacy_commandless and target.command is None
        ):
            continue
        requested_type = str(getattr(resource_type, "value", resource_type) or "").strip()
        target_type = target.resource_type
        target_resource_id = target.resource_id
        legacy_uri = target.uri
        target_command = target.command
        legacy_tenant_target = (
            target_type is None
            and requested_type == "tenant"
            and target_resource_id is None
            and bool(str(legacy_uri or "").strip())
            and bool(str(target_command or "").strip())
        )
        # Null-type targets are ambiguous unless they carry the complete
        # pre-typed legacy shape. Do not let malformed rows become wildcard
        # tenant grants through the path matcher.
        if target_type is None and not legacy_tenant_target:
            LOGGER.warning(
                "Skipping ambiguous permission target id=%s with null resource_type",
                target.target_id,
            )
        if not (target_type == requested_type or legacy_tenant_target):
            continue
        if legacy_tenant_target:
            # A partially migrated legacy target may still expose its route in
            # ``uri`` even though the typed resource_id was not populated.
            # Keep this fallback tenant-scoped only; concrete resource
            # requests must never authorize from a legacy URI field.
            target_resource_id = legacy_uri
        # Before typed resource targets, host tenant URI grants used implicit
        # prefix matching. Preserve that behavior only for path-shaped tenant
        # targets; process_instance/process_definition IDs remain exact unless
        # the target explicitly contains a wildcard or placeholder.
        legacy_tenant_route = (
            (legacy_tenant_target or target_type == requested_type == "tenant")
            and str(target_resource_id or "").startswith("/")
        )
        if not _path_matches(
            str(resource_id), target_resource_id or "", legacy_prefix=legacy_tenant_route
        ):
            continue
        if target.permission not in {action, "all"}:
            continue
        if target.grant_type == "deny":
            return False
        permitted = True
    return permitted


def _path_matches(path: str, uri_pattern: str, *, legacy_prefix: bool = False) -> bool:
    """Match a request path against a permission-target URI.

    Permission targets may contain the SQL-style ``%`` wildcard or the
    YAML-style ``*`` wildcard. The identity importer normally canonicalizes
    ``*`` to ``%``, but accepting both keeps authorization compatible with
    rows seeded by older core versions or written by another importer. Brace
    placeholders such as ``{tenant_id}`` are one path segment so YAML can
    grant ``/m8flow/tenants/{tenant_id}/members*`` without also granting
    registry GET ``/m8flow/tenants/{id}`` or invitation management.
    """
    if "%" not in uri_pattern and "*" not in uri_pattern and "{" not in uri_pattern:
        if legacy_prefix:
            normalized_pattern = uri_pattern.rstrip("/")
            return path == uri_pattern or path.startswith(f"{normalized_pattern}/")
        return path == uri_pattern
    return _compiled_pattern(uri_pattern).fullmatch(path) is not None


@lru_cache(maxsize=1024)
def _compiled_pattern(uri_pattern: str) -> re.Pattern[str]:
    """Regex for a wildcard/placeholder target URI. Targets are a small, fixed set
    (the YAML grants), so compile each once per process rather than per check."""
    regex_parts: list[str] = []
    i = 0
    while i < len(uri_pattern):
        char = uri_pattern[i]
        if char == "%":
            regex_parts.append(".*")
            i += 1
            continue
        if char == "*":
            regex_parts.append(".*")
            i += 1
            continue
        if char == "{":
            close = uri_pattern.find("}", i)
            if close == -1:
                regex_parts.append(re.escape(char))
                i += 1
                continue
            regex_parts.append("[^/]+")
            i = close + 1
            continue
        regex_parts.append(re.escape(char))
        i += 1
    return re.compile("".join(regex_parts))


def _group_identifier_fallback(user: UserModel, path: str, action: str | None = None) -> bool:
    """Load-bearing for just-logged-in multi-org users before YAML grants persist."""
    identifiers = [getattr(group, "identifier", "") or "" for group in _active_tenant_groups(user)]
    if any(item == SUPER_ADMIN_ROLE or item.endswith(":tenant-admin") for item in identifiers):
        return True
    # Editors read only instances they started: the fallback must not
    # imply tenant-wide instance read, or instance_initiator_scope widens them again.
    # Accept HTTP verbs in any case; a call without an action counts as a read (fail closed).
    normalized_action = "read" if action is None else _method_to_action(action)
    tenant_wide_instance_read = (
        normalized_action == "read" and _normalize_authorization_path(path) == _TENANT_WIDE_INSTANCE_READ_PATH
    )
    if not tenant_wide_instance_read and any(item.endswith(":editor") for item in identifiers):
        return True
    if "/onboarding" in path or path.endswith("/tasks") or "/tasks" in path:
        if any(item.endswith(":reviewer") or item.endswith(":editor") or item.endswith(":user") for item in identifiers):
            return True
    return False
