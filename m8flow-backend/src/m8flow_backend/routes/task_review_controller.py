# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from flask import g, request
from sqlalchemy import select

from m8flow_backend import human_task, workflow
from m8flow_backend.auth import require_current_user
from m8flow_backend.authorization import (
    actor_is_super_admin,
    can_manage_task_assignments,
    can_reassign_task,
    task_management_scope,
    database_permission,
    instance_initiator_scope,
    user_has_permission,
)
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.errors import ApiError
from m8flow_backend.helpers.response_helper import handle_api_errors, success_response
from m8flow_backend.auth import require_selected_tenant_id, require_tenant_id, resolve_read_tenant_id
from m8flow_backend.auth.tenant_context import (
    tenant_id_from_selected_cookie,
    tenant_override_for_super_admin,
)
from m8flow_backend.workflow.task_assignment import assignee_choices, run_assignment
from m8flow_backend.workflow.task_search import count_tasks, search_tasks
from m8flow_core import api
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.tenant import M8flowTenantModel
from m8flow_core.models.user import UserModel
from m8flow_core.models.work_item import WorkItemModel

def _iso_datetime(value: datetime | None) -> str | None:
    """Serialize a native core timestamp as UTC ISO-8601."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _clamp_page_args() -> tuple[int, int]:
    """page/per_page parsing + clamp, mirroring process_instances_controller."""
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = max(1, min(int(request.args.get("per_page", 20)), 100))
    except (TypeError, ValueError):
        per_page = 20
    return page, per_page


def _initiator_name_by_instance(
    session: Any, instance_ids: set[int]
) -> dict[int, str | None]:
    """Process-instance id -> initiator display name (or None). Batched to avoid
    N+1. Ids are globally unique, so no tenant filter is needed for this lookup
    (the caller's rows are already tenant-scoped)."""
    if not instance_ids:
        return {}
    stmt = (
        select(
            ProcessInstanceModel.id,
            UserModel.display_name,
            UserModel.username,
        )
        .outerjoin(UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id)
        .where(ProcessInstanceModel.id.in_(instance_ids))
    )
    out: dict[int, str | None] = {}
    for instance_id, display_name, username in session.execute(stmt):
        out[instance_id] = display_name or username
    return out


def _tenant_name_by_id(session: Any, tenant_ids: set[str]) -> dict[str, str]:
    if not tenant_ids:
        return {}
    tenants = session.scalars(
        select(M8flowTenantModel).where(M8flowTenantModel.id.in_(tenant_ids))
    ).all()
    return {tenant.id: tenant.name for tenant in tenants}


def require_task_candidate(session: Any, user: UserModel, task: WorkItemModel) -> None:
    """Restrict task details and submission to current eligible candidates.

    This also applies to completed tasks so visibility follows current lane
    membership. Super administrators retain read access. Callers first verify
    the task's tenant; inaccessible detail records return 404.
    """
    if (
        not actor_is_super_admin(user)
        and not workflow.is_task_candidate(
            session, tenant_id=task.m8f_tenant_id, work_item_id=task.id, user_id=user.id
        )
    ):
        raise ApiError("not_found", "Task not found", 404)


@handle_api_errors
@require_permission(
    uri="/m8flow/task-review-access",
    group_fallback=False,
)
def list_task_review():
    """Task Review inbox: the caller's pending human tasks (super-admin: every
    tenant's, optionally scoped with ?tenantId=). Denied callers receive 403.
    Non-super-admins need the m8flow_selected_tenant cookie (own active tenant
    only).
    """
    user = require_current_user()
    session = g.db_session
    super_admin = actor_is_super_admin(user)
    page, per_page = _clamp_page_args()

    own_tenant_id = tenant_id_from_selected_cookie()
    if not super_admin and not own_tenant_id:
        raise ApiError("tenant_required", "m8flow_selected_tenant cookie is required", 400)
    if own_tenant_id:
        g.m8flow_tenant_id = own_tenant_id
    override = tenant_override_for_super_admin(is_super_admin=super_admin)
    scope_tenant_id = (override or None) if super_admin else own_tenant_id

    sort = "oldest" if request.args.get("sort") == "oldest" else "newest"
    assignment = request.args.get("assignment", "all")
    if assignment not in {"all", "unassigned", "mine", "team"}:
        raise ApiError("invalid_assignment_filter", "Unknown task assignment filter", 400)
    if assignment == "team" and (
        scope_tenant_id is None or not can_manage_task_assignments(session, user, scope_tenant_id)
    ):
        raise ApiError("permission_denied", "Select a tenant where you can manage task assignments", 403)
    include_candidates = database_permission(user, "GET", "/m8flow/task-review-access", session=session)
    start = (page - 1) * per_page
    if super_admin:
        page_rows, total = workflow.page_pending_tasks_for_super_admin(
            session, tenant_id=scope_tenant_id, limit=per_page, offset=start, sort=sort,
            assignment=assignment, user_id=user.id,
        )
    else:
        # Paged in SQL; the count shares the list's assignment and suspended filters.
        page_rows = workflow.list_pending_tasks_for_user(
            session,
            tenant_id=scope_tenant_id,
            user_id=user.id,
            limit=per_page,
            offset=start,
            sort=sort,
            assignment=assignment,
            include_candidates=include_candidates,
            team_scope=task_management_scope(session, user, scope_tenant_id) if assignment == "team" else None,
        )
        total = workflow.count_pending_tasks(
            session, tenant_id=scope_tenant_id, user_id=user.id,
            assignment=assignment, include_candidates=include_candidates,
            team_scope=task_management_scope(session, user, scope_tenant_id) if assignment == "team" else None,
        )

    # ``work_item`` is the canonical claim-state row in m8flow-core
    # 0.2.0.  Keep the fallback for databases while the additive migration is
    # being rolled out, but never prefer the duplicated human_task state when
    # a normalized row exists.
    work_items = {
        item.id: item
        for item in session.scalars(
            select(WorkItemModel).where(
                WorkItemModel.id.in_([row.id for row in page_rows]),
                WorkItemModel.m8f_tenant_id.in_({row.m8f_tenant_id for row in page_rows}),
            )
        )
    }

    initiator_by_instance = _initiator_name_by_instance(
        session, {row.process_instance_id for row in page_rows}
    )
    name_by_tenant = _tenant_name_by_id(session, {row.m8f_tenant_id for row in page_rows})
    owner_names = _owner_names(session, page_rows)

    results = [
        {
            "id": row.id,
            "task_title": row.task_title,
            "task_name": row.task_name,
            "process_model_display_name": row.process_model_display_name,
            "process_instance_id": row.process_instance_id,
            "submitted_by": initiator_by_instance.get(row.process_instance_id),
            "status": (
                work_items[row.id].task_status
                if row.id in work_items
                else row.task_status
            ),
            "created_at": _iso_datetime(
                work_items[row.id].created_at
                or row.created_at
                if row.id in work_items
                else row.created_at
            ),
            "tenant_name": name_by_tenant.get(row.m8f_tenant_id) or row.m8f_tenant_id,
            **_assignment_fields(row, user.id, owner_names),
        }
        for row in page_rows
    ]
    payload = {"results": results, "pagination": {"page": page, "per_page": per_page, "total": total}}
    payload["can_manage_assignments"] = scope_tenant_id is not None and can_manage_task_assignments(
        session, user, scope_tenant_id
    )
    return success_response(payload, 200)


def _search_scope(session: Any, user: UserModel, body: dict) -> tuple[str, int | None]:
    """Return the search tenant and candidate. Super-admins name the tenant explicitly."""
    if actor_is_super_admin(user):
        tenant_id = body.get("tenantId")
        if not tenant_id:
            raise ApiError("tenant_required", "tenantId is required for task search", 400)
        if session.get(M8flowTenantModel, tenant_id) is None:
            raise ApiError("not_found", "Tenant not found", 404)
        g.m8flow_tenant_id = tenant_id
        return tenant_id, None
    return require_selected_tenant_id(), user.id


@handle_api_errors
@require_permission(group_fallback=False)
def count_task_review(body: dict):
    user = require_current_user()
    session = g.db_session
    tenant_id, candidate_id = _search_scope(session, user, body)
    counts = count_tasks(
        session, tenant_id=tenant_id, candidate_id=candidate_id,
        include_candidates=database_permission(user, "GET", "/m8flow/task-review-access", session=session),
        actor_id=user.id, queries=body["queries"],
    )
    return success_response({"counts": counts})


@handle_api_errors
@require_permission(group_fallback=False)
def search_task_review(body: dict):
    user = require_current_user()
    session = g.db_session
    tenant_id, candidate_id = _search_scope(session, user, body)
    rows, total, values, options = search_tasks(
        session, tenant_id=tenant_id, candidate_id=candidate_id,
        include_candidates=database_permission(user, "GET", "/m8flow/task-review-access", session=session),
        actor_id=user.id, body=body,
    )
    initiators = _initiator_name_by_instance(session, {row.process_instance_id for row in rows})
    tenant_names = _tenant_name_by_id(session, {tenant_id} if rows else set())
    results = []
    for row in rows:
        completed = row.completed and row.task_status == "COMPLETED"
        completer = row.completed_by_user if completed else None
        owner = row.actual_owner
        lane = row.lane_assignment
        results.append({
            "id": row.id,
            "task_guid": row.task_guid,
            "task_title": row.task_title,
            "task_name": row.task_name,
            "process_model_identifier": row.process_instance.process_model_identifier,
            "process_model_display_name": row.process_model_display_name,
            "process_instance_id": row.process_instance_id,
            "submitted_by": initiators.get(row.process_instance_id),
            "status": row.task_status,
            "created_at": _iso_datetime(row.created_at),
            "tenant_name": tenant_names.get(tenant_id) or tenant_id,
            "assignee_id": row.actual_owner_id,
            "assignee": (owner.display_name or owner.username) if owner else None,
            "lane_group": {"id": lane.id, "name": lane.name} if lane else None,
            "completed_at": _iso_datetime(row.updated_at) if completed else None,
            "completed_by_user_id": row.completed_by_user_id if completed else None,
            "completed_by": (completer.display_name or completer.username) if completer else None,
            "variables": values.get(row.id, {}),
        })
    result = {
        "results": results,
        "pagination": {"page": body.get("page", 1), "per_page": body.get("per_page", 20), "total": total},
    }
    if options is not None:
        result["filter_options"] = options
    return success_response(result)


@handle_api_errors
@require_permission(
    uri="/m8flow/task-review-access/{work_item_id}",
    forbidden_message="Not allowed to view this task",
    group_fallback=False,
)
def get_task_review(work_item_id: int):
    """Composite Task Review detail: task header + form + outcomes + approval
    chain + activity feed + instance summary. Permission denial -> 403;
    missing or not-visible tasks (including other-tenant) -> 404.
    Super-admin with no selected tenant reads any tenant's task (read-only).
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    task = session.get(WorkItemModel, work_item_id)
    if task is None or (tenant_id is not None and task.m8f_tenant_id != tenant_id):
        raise ApiError("not_found", "Task not found", 404)
    # Re-key onto the task's own tenant so the readers below stay single-tenant
    # even for an all-tenants super-admin read (same as _instance_or_404).
    tenant_id = task.m8f_tenant_id
    work_item = task
    # Assignment managers open any open task in the tenant to (re)assign it.
    managing = can_reassign_task(session, user, task)
    if not managing:
        require_task_candidate(session, user, task)

    instance_row = session.execute(
        select(ProcessInstanceModel, UserModel.display_name, UserModel.username)
        .outerjoin(UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id)
        .where(
            ProcessInstanceModel.id == task.process_instance_id,
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    instance = instance_row[0] if instance_row is not None else None
    submitted_by = (instance_row[1] or instance_row[2]) if instance_row is not None else None

    form = human_task.form_schema_for_task(session, tenant_id=tenant_id, work_item=task)
    outcomes = human_task.outcomes_for_task(
        session, tenant_id=tenant_id, work_item_id=work_item_id
    )
    approval_chain = workflow.list_human_tasks_for_instance(
        session, tenant_id=tenant_id, process_instance_id=task.process_instance_id
    )
    activity = workflow.list_instance_events(
        session, tenant_id=tenant_id, process_instance_id=task.process_instance_id,
    )

    # Link the instance page only when its read gate would let this caller in:
    # reviewers have no instance read; own-instance readers open instances they
    # started or have a task in, which includes this one.
    can_open_instance = (
        instance is not None
        and user_has_permission(user, "GET", "/process-instances/for-me", session=session)
        and (
            instance_initiator_scope(user, session=session) is None
            or any(
                workflow.instance_relation(
                    session, process_instance_id=instance.id, user_id=user.id
                ).values()
            )
        )
    )
    instance_payload: dict[str, Any] = {
        "id": task.process_instance_id,
        "status": instance.status if instance is not None else None,
        "started_at": (
            _iso_datetime(instance.started_at) if instance is not None else None
        ),
        "last_milestone_bpmn_name": (
            instance.last_milestone_bpmn_name if instance is not None else None
        ),
        "detail_path": (
            f"/process-instances/{task.process_instance_id}" if can_open_instance else None
        ),
    }

    payload = {
        "task": {
            "id": task.id,
            # Super-admins scope follow-up action calls with ?tenantId= from this.
            "tenant_id": task.m8f_tenant_id,
            "task_title": task.task_title,
            "task_name": task.task_name,
            "task_type": task.task_type,
            "status": work_item.task_status if work_item is not None else task.task_status,
            "completed": work_item.completed if work_item is not None else task.completed,
            "process_model_display_name": task.process_model_display_name,
            "bpmn_process_identifier": task.bpmn_process_identifier,
            "submitted_by": submitted_by,
            "created_at": _iso_datetime(task.created_at),
            **_assignment_fields(task, user.id, _owner_names(session, [task])),
        },
        "form": form,
        "instructions": human_task.instructions_for_task(
            session, tenant_id=tenant_id, work_item=task
        ),
        "outcomes": outcomes,
        "approval_chain": approval_chain,
        "activity": activity,
        "instance": instance_payload,
    }
    return success_response(payload, 200)


@handle_api_errors
@require_permission(
    uri="/m8flow/task-review-access/{work_item_id}/submit",
    forbidden_message="Not allowed to submit this task",
    group_fallback=False,
)
def submit_task_review(work_item_id: int):
    """Submit a Task Review: atomic claim-then-complete via
    human_task.submit_external_form. Body is the filled-in task form (its schema
    fields) plus the reserved `outcome` gateway variable -> task_payload (null
    values dropped). forbidden -> 403, not-visible -> 404, already-completed /
    invalid state -> 409 (mapped from BpmnCoreError via workflow.claim/complete),
    missing required form fields -> 400 (checked only after the claim succeeds).

    The Task Review route requires a dedicated module submission permission, and
    the caller may submit only tasks assigned to them (require_task_candidate);
    submit_external_form still performs authoritative task command
    authorization and task-assignment checks.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = require_tenant_id(user)

    task = session.get(WorkItemModel, work_item_id)
    if task is None or task.m8f_tenant_id != tenant_id:
        raise ApiError("not_found", "Task not found", 404)
    if task.lane_assignment_id is not None and not workflow.is_task_candidate(
        session, tenant_id=tenant_id, work_item_id=work_item_id, user_id=user.id,
    ):
        raise ApiError("permission_denied", "User is not assigned to this task", 403)
    require_task_candidate(session, user, task)

    body = request.get_json(silent=True) or {}
    # Forward the whole submitted form as the task payload: the task's own form
    # fields (rendered from its JSON schema) plus the reserved `outcome` gateway
    # variable when an outcome was chosen. Null values are dropped so an unset
    # optional field doesn't overwrite existing task data. There is no special
    # "comment" key -- a comment is just a form field when the schema defines one.
    task_payload: dict[str, Any] = {
        key: value for key, value in body.items() if value is not None
    }
    result = human_task.submit_external_form(
        session,
        tenant_id=tenant_id,
        work_item_id=work_item_id,
        user_id=user.id,
        task_payload=task_payload or None,
        # Server-side guard: a form-backed task can't be completed without its
        # required fields (the designer validates too, but isn't authoritative).
        require_fields=True,
    )
    return _task_submission_response(result)


def _owner_names(session, rows: list[WorkItemModel]) -> dict[int, str]:
    owner_ids = {row.actual_owner_id for row in rows if row.actual_owner_id is not None}
    if not owner_ids:
        return {}
    return {
        user_id: display_name or username
        for user_id, display_name, username in session.execute(
            select(UserModel.id, UserModel.display_name, UserModel.username).where(UserModel.id.in_(owner_ids))
        )
    }


def _assignment_fields(
    task: WorkItemModel, viewer_id: int, owner_names: dict[int, str]
) -> dict[str, Any]:
    return {
        "assigned_to": owner_names.get(task.actual_owner_id) if task.actual_owner_id is not None else None,
        "assigned_to_me": task.actual_owner_id == viewer_id,
        "claimed_at": _iso_datetime(task.claimed_at),
    }


def _review_task(work_item_id: int) -> tuple[UserModel, WorkItemModel]:
    user = require_current_user()
    tenant_id = require_tenant_id(user)
    task = g.db_session.get(WorkItemModel, work_item_id)
    if task is None or task.m8f_tenant_id != tenant_id:
        raise ApiError("not_found", "Task not found", 404)
    return user, task


@handle_api_errors
@require_permission(group_fallback=False)
def list_task_assignees(work_item_id: int):
    user, task = _review_task(work_item_id)
    return success_response(assignee_choices(
        g.db_session, task=task, actor=user,
        group_key=request.args.get("group"), query=request.args.get("query", ""),
    ), 200)


@handle_api_errors
@require_permission(
    group_fallback=False,
    forbidden_message="This action is unavailable for the task's current assignment",
    allow_claim_conflict=True,
)
def change_task_assignment(work_item_id: int, assignment_action: str):
    user, task = _review_task(work_item_id)
    session = g.db_session
    body = request.get_json(silent=True) or {}
    if assignment_action == "submit-claimed":
        verified_ids = (user.id,) if actor_is_super_admin(user) else ()
        with api.verified_tenant_members_scope(task.m8f_tenant_id, verified_ids):
            result = human_task.submit_claimed_form(
                session, work_item=task, user_id=user.id,
                task_payload={key: value for key, value in body.items() if value is not None},
            )
        return _task_submission_response(result)
    updated = run_assignment(session, task=task, actor=user, action=assignment_action, body=body)
    return success_response(
        _assignment_fields(updated, user.id, _owner_names(session, [updated])), 200
    )


def _task_submission_response(result: workflow.TaskCompletionResult):
    process_complete = result.status == "complete"
    # A 200 already means the task was completed; spell it out so the response
    # doesn't read as a failure just because the *process* status is an ongoing
    # state like "user_input_required" (the workflow advanced to its next step).
    message = (
        "Task completed. The process is now complete."
        if process_complete
        else "Task completed. The process has advanced to the next step."
    )
    return success_response(
        {
            "process_instance_id": result.process_instance_id,
            "process_status": result.status,
            "process_complete": process_complete,
            "message": message,
        },
        200,
    )
