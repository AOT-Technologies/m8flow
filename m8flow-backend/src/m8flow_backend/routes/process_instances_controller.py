# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from typing import Any

from flask import g, request
from sqlalchemy import select

from m8flow_backend import workflow
from m8flow_backend.auth import require_current_user
from m8flow_backend.authorization import instance_initiator_scope, user_has_permission
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.errors import ApiError
from m8flow_backend.helpers.response_helper import handle_api_errors, success_response
from m8flow_backend.auth import require_tenant_id, resolve_read_tenant_id

_EMPTY_PAGE = {"results": [], "pagination": {"count": 0, "total": 0, "pages": 0}}
# Read gate for every instance view: tenant-wide readers match it through their
# /process-instances grant, submitters through their own-instance grant. Handlers
# then narrow to the caller's own instances via instance_initiator_scope.
_OWN_INSTANCES_URI = "/process-instances/for-me"


def _attach_tenant_names(session, rows) -> None:
    """Add `tenant_name` to cross-tenant rows so the UI can tell them apart.

    Only called on all-tenants reads, so the normal tenant-scoped path costs
    no extra query. Same lookup as home_controller's recent-instances list.
    """
    from m8flow_core.models.tenant import M8flowTenantModel

    tenant_ids = {row.get("tenant_id") for row in rows if row.get("tenant_id")}
    if not tenant_ids:
        return
    name_by_id = {
        tenant.id: tenant.name
        for tenant in session.scalars(
            select(M8flowTenantModel).where(M8flowTenantModel.id.in_(tenant_ids))
        )
    }
    for row in rows:
        tid = row.get("tenant_id")
        if tid:
            row["tenant_name"] = name_by_id.get(tid) or tid


def _instance_or_404(
    session, process_instance_id: int, tenant_id: str | None, user=None, *, manage: bool = False
):
    """Load an instance and enforce tenant scoping, or 404.

    ``tenant_id`` None means "all tenants" -- only ever produced by
    ``resolve_read_tenant_id`` for a verified super-admin, so no tenant
    predicate is applied then. Returns the instance so callers can re-key
    their follow-up reads onto its own concrete tenant.

    With ``user``, a caller without tenant-wide instance read also gets 404 for an
    instance they neither started nor have a task assigned in;
    with ``manage`` (lifecycle writes), for any instance they did not start.

    Replaces the identical three-line block formerly repeated in every
    instance tab; a fix applied to only one of those left the siblings broken.
    """
    from m8flow_core.models.process_instance import ProcessInstanceModel

    instance = session.get(ProcessInstanceModel, process_instance_id)
    if instance is None or (tenant_id is not None and instance.m8f_tenant_id != tenant_id):
        raise ApiError("not_found", "Process instance not found", 404)
    viewer_id = instance_initiator_scope(user, session=session) if user is not None else None
    if viewer_id is not None:
        relation = workflow.instance_relation(session, process_instance_id=instance.id, user_id=viewer_id)
        if not (relation["started_by_me"] or (relation["assigned_to_me"] and not manage)):
            raise ApiError("not_found", "Process instance not found", 404)
    return instance


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="empty",
    empty_response=_EMPTY_PAGE,
)
def list_process_instances():
    """Designer Process Instances list. A super-admin who selected "All
    Tenants" (no concrete tenant) gets the merged cross-tenant list, with
    each row carrying its own `tenant_id`/`tenant_name`; everyone else is
    tenant-scoped as before. Denied callers get an empty page (200), not 403 —
    mirrors `list_process_models`'s own convention.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    status = request.args.get("status") or None
    search = request.args.get("search") or None
    started_by = request.args.get("started_by") or None
    scope = request.args.get("scope") or None
    if scope is not None and scope not in workflow.INSTANCE_SCOPES:
        raise ApiError("invalid_scope", f"scope must be one of {', '.join(workflow.INSTANCE_SCOPES)}", 400)
    completed = request.args.get("completed") or None
    if completed is not None and completed != "today":
        raise ApiError("invalid_completed", "completed must be 'today'", 400)
    has_failed_cancel = request.args.get("has_failed_cancel") or None
    if has_failed_cancel not in (None, "true", "false"):
        raise ApiError("invalid_has_failed_cancel", "has_failed_cancel must be true or false", 400)
    sort = request.args.get("sort") or None
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = max(1, min(int(request.args.get("per_page", 25)), 100))
    except (TypeError, ValueError):
        per_page = 25

    rows, pagination = workflow.list_instances_for_designer(
        session,
        tenant_id=tenant_id,
        status=status,
        search=search,
        started_by=started_by,
        sort=sort,
        page=page,
        per_page=per_page,
        # Own-instance readers are always narrowed (started or assigned);
        # tenant-wide readers only when they pick a scope.
        viewer_id=user.id if scope or instance_initiator_scope(user, session=session) else None,
        scope=scope,
        user_id=user.id,
        completed_today=completed == "today",
        has_failed_cancel=None if has_failed_cancel is None else has_failed_cancel == "true",
    )
    if tenant_id is None:
        _attach_tenant_names(session, rows)
    return success_response({"results": rows, "pagination": pagination}, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="empty",
    empty_response={"owners": [], "owner_options": []},
)
def list_process_instance_owners():
    """Distinct process-instance initiators for the tenant — populates the
    Process Instances list's "started by" filter dropdown. Same concrete-
    tenant + permission posture as `list_process_instances`: denied callers
    get an empty list (200), not a 403.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)
    # Own-instance readers only ever see themselves: no other initiator to list.
    if instance_initiator_scope(user, session=session) is not None:
        return success_response({"owners": [], "owner_options": []}, 200)

    owners = workflow.list_instance_owners_for_designer(session, tenant_id=tenant_id)
    owner_options = workflow.list_instance_owner_options_for_designer(
        session, tenant_id=tenant_id
    )
    return success_response({"owners": owners, "owner_options": owner_options}, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def get_process_instance(process_instance_id: int):
    """Designer Process Instance detail: metadata + source BPMN XML + per-
    task runtime state (for diagram highlighting). Denied or missing
    instance -> 404 (no existence-hiding distinction needed either way —
    same convention as `get_process_model`).
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)
    _instance_or_404(session, process_instance_id, tenant_id, user)

    detail = workflow.get_instance_detail_for_designer(
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        to_task_guid=request.args.get("to_task_guid") or None,
        bpmn_process_identifier=request.args.get("bpmn_process_identifier") or None,
    )
    if detail is None:
        raise ApiError("not_found", "Process instance not found", 404)
    # Full BPMN XML requires file-read permission on the diagram's model.
    # Other instance readers receive a diagram with model logic removed.
    # A called child's diagram requires file-read permission on the child model.
    diagram_model_identifier = (detail["called_process"] or {}).get(
        "process_model_identifier", detail["process_model_identifier"]
    )
    can_read_files = user_has_permission(
        user,
        "GET",
        f"/process-model-files/{diagram_model_identifier}",
        session=session,
    )
    if not can_read_files and detail["bpmn_xml"]:
        detail["bpmn_xml"] = workflow.diagram_only_bpmn_xml(detail["bpmn_xml"])
    detail.update(workflow.instance_relation(session, process_instance_id=process_instance_id, user_id=user.id))
    if tenant_id is None:
        _attach_tenant_names(session, [detail])
    return success_response(detail, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
@require_permission(
    uri="/task-data/{process_instance_id}",
    on_deny="404",
    forbidden_message="Process instance not found",
)
def get_process_instance_task(process_instance_id: int, task_guid: str):
    """Diagram task modal: one task + its data. Instance read (as
    ``get_process_instance``, so own-instance readers only reach instances they
    started or have a task in) plus the ``read-task-data`` grant.
    Missing / denied / foreign -> 404.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    instance = _instance_or_404(session, process_instance_id, tenant_id, user)
    task = workflow.get_instance_task_for_designer(
        session,
        tenant_id=instance.m8f_tenant_id,
        process_instance_id=process_instance_id,
        task_guid=task_guid,
    )
    if task is None:
        raise ApiError("not_found", "Task not found", 404)
    return success_response(task, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def list_process_instance_events(process_instance_id: int):
    """Events tab for one process instance. Same tenant + permission
    posture as ``get_process_instance`` (authorize as GET on the instance,
    not a new URI). Missing or denied instance → 404.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    # Re-key onto the instance's own tenant so the tab readers below stay
    # single-tenant even for an all-tenants super-admin read.
    instance = _instance_or_404(session, process_instance_id, tenant_id, user)
    tenant_id = instance.m8f_tenant_id

    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = max(1, min(int(request.args.get("per_page", 50)), 100))
    except (TypeError, ValueError):
        per_page = 50

    payload = workflow.list_instance_events_for_designer(
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        event_type=request.args.get("event_type") or None,
        task_type=request.args.get("task_type") or None,
        page=page,
        per_page=per_page,
    )
    return success_response(payload, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def list_process_instance_milestones(process_instance_id: int):
    """Milestones tab: zero or one current last milestone. Same tenant +
    permission as ``get_process_instance``. Missing or denied → 404.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    # Re-key onto the instance's own tenant so the tab readers below stay
    # single-tenant even for an all-tenants super-admin read.
    instance = _instance_or_404(session, process_instance_id, tenant_id, user)
    tenant_id = instance.m8f_tenant_id

    rows = workflow.list_instance_milestones_for_designer(
        session, tenant_id=tenant_id, process_instance_id=process_instance_id
    )
    return success_response({"results": rows}, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def list_process_instance_completable_tasks(process_instance_id: int):
    """Tasks I can complete: incomplete human tasks on this instance
    where the current user is a candidate. Same tenant + permission as
    ``get_process_instance``. Missing or denied → 404. Empty ``results``
    when the caller has no candidate tasks (including tenant-admin /
    super-admin who are not themselves candidates).
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    # Re-key onto the instance's own tenant so the tab readers below stay
    # single-tenant even for an all-tenants super-admin read.
    instance = _instance_or_404(session, process_instance_id, tenant_id, user)
    tenant_id = instance.m8f_tenant_id

    rows = workflow.list_completable_tasks_for_designer(
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        user_id=user.id,
    )
    return success_response({"results": rows}, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def list_process_instance_pending_tasks(process_instance_id: int):
    """Pending tasks: every incomplete human task on this instance with who
    it is waiting for, and ``can_complete`` for the current user. Same tenant
    + permission as ``get_process_instance``. Missing or denied → 404.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)
    instance = _instance_or_404(session, process_instance_id, tenant_id, user)

    rows = workflow.list_pending_tasks_for_designer(
        session,
        tenant_id=instance.m8f_tenant_id,
        process_instance_id=process_instance_id,
        user_id=user.id,
    )
    # Go opens Task Review: a candidate who cannot submit there would land on
    # Home instead, so can_complete also needs the submit grant.
    can_submit = user_has_permission(
        user, "POST", "/m8flow/task-review-access/{id}/submit", session=session
    )
    rows = [{**row, "can_complete": row["can_complete"] and can_submit} for row in rows]
    return success_response({"results": rows}, 200)


@handle_api_errors
@require_permission(
    uri=_OWN_INSTANCES_URI,
    on_deny="404",
    forbidden_message="Process instance not found",
)
def list_process_instance_completed_tasks(process_instance_id: int):
    """Tasks tab: Completed by me and All completed. Same tenant +
    permission as ``get_process_instance``. Missing or denied → 404.
    Task is title + name, not the approval-chain owner ``name``.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = resolve_read_tenant_id(user)

    # Re-key onto the instance's own tenant so the tab readers below stay
    # single-tenant even for an all-tenants super-admin read.
    instance = _instance_or_404(session, process_instance_id, tenant_id, user)
    tenant_id = instance.m8f_tenant_id

    payload = workflow.list_completed_tasks_for_designer(
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        user_id=user.id,
    )
    return success_response(payload, 200)


def _lifecycle_write(process_instance_id: int, action: str, **options: Any):
    """Terminate, cancel, suspend, resume, or retry through ``workflow``.

    Route wrappers deny missing execute permission with 403 before looking up
    the instance. For permitted callers, missing, cross-tenant, or out-of-scope
    instances return 404. Own-instance readers can manage only instances they
    started, even if they have a task in another instance.
    Invalid lifecycle states return 409.
    """
    user = require_current_user()
    session = g.db_session
    # Writes stay strict: a lifecycle change must land in exactly one tenant,
    # so no all-tenants relaxation here (resolve_read_tenant_id is read-only).
    tenant_id = require_tenant_id(user)

    _instance_or_404(session, process_instance_id, tenant_id, user, manage=True)
    user_id = user.id
    if action == "retry":
        # Finish request-time identity and permission sync before retry owns the session.
        session.commit()

    writers = {
        "suspend": workflow.suspend_instance,
        "resume": workflow.resume_instance,
        "retry": workflow.retry_instance,
        "terminate": workflow.terminate_instance,
        "cancel": workflow.cancel_instance,
    }
    updated = writers[action](
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        user_id=user_id,
        **options,
    )
    session.flush()
    return success_response({"id": updated.id, "status": updated.status}, 200)


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to change this process instance",
)
def suspend_process_instance(process_instance_id: int):
    return _lifecycle_write(process_instance_id, "suspend")


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to change this process instance",
)
def resume_process_instance(process_instance_id: int):
    return _lifecycle_write(process_instance_id, "resume")


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to change this process instance",
)
def terminate_process_instance(process_instance_id: int):
    return _lifecycle_write(process_instance_id, "terminate")


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to change this process instance",
)
def cancel_process_instance(process_instance_id: int):
    """Undo the instance's completed work, then end it as ``cancelled``.

    Optional JSON body ``{"reason": "..."}``; the reason is kept with the
    cancel and shown on the ``process_instance_cancel_requested`` event.
    """
    body = request.get_json(silent=True) or {}  # shape and length checked by the OpenAPI schema
    return _lifecycle_write(process_instance_id, "cancel", reason=body.get("reason"))


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to change this process instance",
)
def retry_process_instance(process_instance_id: int):
    return _lifecycle_write(process_instance_id, "retry")


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}/task-runs/{task_run_id}/retry",
    forbidden_message="Not permitted to retry tasks in this process instance",
)
def get_task_retry_availability(process_instance_id: int, task_run_id: str):
    """Return whether one failed task run can be retried and its attempt history."""
    task_run_id = task_run_id.lower()
    user = require_current_user()
    session = g.db_session
    tenant_id = require_tenant_id(user)
    instance = _instance_or_404(session, process_instance_id, tenant_id, user, manage=True)
    availability = workflow.task_retry_availability(
        session,
        tenant_id=instance.m8f_tenant_id,
        process_instance_id=instance.id,
        task_run_id=task_run_id,
        user_id=user.id,
    )
    attempt_details = workflow.task_retry_attempt_details(
        session,
        tenant_id=instance.m8f_tenant_id,
        process_instance_id=instance.id,
        task_run_id=task_run_id,
    )
    return success_response(
        {
            "available": availability.available,
            "reason": availability.reason.value if availability.reason is not None else None,
            "attempt_limit": availability.attempt_limit,
            "attempts_used": availability.attempts_used,
            "attempts_remaining": availability.attempts_remaining,
            "attempts": [
                {
                    "attempt_number": attempt.attempt_number,
                    "outcome": attempt.outcome,
                    "started_at": attempt.started_at.isoformat(),
                    "finished_at": (
                        attempt.finished_at.isoformat() if attempt.finished_at is not None else None
                    ),
                    "failure_type": attempt.failure_type,
                    "actor": attempt_details.get(attempt.attempt_number, {}).get("actor"),
                    "failure_message": attempt_details.get(attempt.attempt_number, {}).get(
                        "failure_message"
                    ),
                }
                for attempt in availability.attempts
            ],
        },
        200,
    )


@handle_api_errors
@require_permission(
    action="execute",
    uri="/process-instances/{process_instance_id}/task-runs/{task_run_id}/retry",
    forbidden_message="Not permitted to retry tasks in this process instance",
)
def retry_failed_task_run(process_instance_id: int, task_run_id: str):
    """Retry a specific failed task run in the existing process instance."""
    task_run_id = task_run_id.lower()
    user = require_current_user()
    session = g.db_session
    tenant_id = require_tenant_id(user)
    instance = _instance_or_404(session, process_instance_id, tenant_id, user, manage=True)
    retried = workflow.retry_failed_task_run(
        session,
        tenant_id=instance.m8f_tenant_id,
        process_instance_id=instance.id,
        task_run_id=task_run_id,
        user_id=user.id,
    )
    session.flush()
    return success_response(
        {"id": retried.id, "status": retried.status, "task_run_id": task_run_id}, 200
    )


@handle_api_errors
@require_permission(
    uri="/process-instances/{process_instance_id}",
    forbidden_message="Not permitted to delete this process instance",
)
def delete_process_instance(process_instance_id: int):
    """Permanently delete a finished (complete / terminated / error) instance.
    RBAC: DELETE on the instance URI (YAML delete on ``/process-instances/*``).
    Missing, other tenant, or (for own-instance readers) started by someone
    else, even one they have a task in -> 404; still active or suspended -> 409.
    """
    user = require_current_user()
    session = g.db_session
    tenant_id = require_tenant_id(user)
    _instance_or_404(session, process_instance_id, tenant_id, user, manage=True)
    workflow.delete_instance(session, tenant_id=tenant_id, process_instance_id=process_instance_id)
    return success_response({"id": process_instance_id, "deleted": True}, 200)
