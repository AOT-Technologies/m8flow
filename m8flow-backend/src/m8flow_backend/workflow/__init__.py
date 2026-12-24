# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import hashlib
import json
import keyword
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter
from inspect import Parameter, signature
from threading import Lock
from types import SimpleNamespace
from typing import Any

from lxml import etree
from sqlalchemy import and_, case, column, delete, exists, false as sa_false, true as sa_true, func, inspect as sa_inspect, not_, or_, select, table, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from m8flow_core import api
from m8flow_core.errors import BpmnCoreError, InvalidStateError, ServiceTaskExecutionError
from m8flow_core.models.bpmn_process_definition import (
    BpmnProcessDefinitionModel,
    PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY,
)
from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
from m8flow_core.models.scheduler_job import SchedulerJobModel, SchedulerJobType
from m8flow_core.models.signals import SignalSubscriptionModel
from m8flow_core.models.work_item import WorkItemModel
from m8flow_core.models.work_item_user import WorkItemUserModel
from m8flow_core.services.signal_registry import MANAGED_SIGNAL_STARTS
from m8flow_backend.errors import ApiError, map_bpmn_error
from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases, ProcessModelRelease
from m8flow_backend.auth import is_super_admin_request
from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id
from m8flow_backend.observability.log_sanitize import sanitize_log_value
from m8flow_backend.workflow.process_model_tests import run_process_model_tests as run_process_model_tests
from m8flow_backend.workflow.script_unit_tests import (
    add_script_unit_test as add_script_unit_test,
    list_script_unit_tests as list_script_unit_tests,
    run_script_unit_test as run_script_unit_test,
    run_stored_script_unit_test as run_stored_script_unit_test,
)
from m8flow_telemetry.metrics import (
    record_process_instance_created,
    record_process_instance_active_delta,
    record_process_instance_terminal,
    record_task_completed,
)

LOGGER = logging.getLogger(__name__)

_CALL_ACTIVITY_INDEX_CACHE_MAX_ENTRIES = 128
_CallActivityDefinitionReference = tuple[int, str, str]
_CallActivityMalformedDefinition = tuple[str, str, str]
_CallActivityDefinitionIndex = tuple[
    dict[str, tuple[_CallActivityDefinitionReference, ...]],
    tuple[_CallActivityMalformedDefinition, ...],
]
_CALL_ACTIVITY_INDEX_CACHE: OrderedDict[
    tuple[object, str], tuple[tuple[Any, ...], _CallActivityDefinitionIndex]
] = OrderedDict()
_CALL_ACTIVITY_INDEX_CACHE_LOCK = Lock()
_SPIFF_WORKFLOW_TASK_EXCEPTION_MODULE = "SpiffWorkflow.bpmn.exceptions"

_TERMINAL_INSTANCE_STATUSES = frozenset(
    {
        ProcessInstanceStatus.complete.value,
        ProcessInstanceStatus.error.value,
        ProcessInstanceStatus.terminated.value,
        ProcessInstanceStatus.cancelled.value,
        "complete",
        "error",
        "terminated",
        "cancelled",
    }
)


def _map_execution_error(session: Session, error: BpmnCoreError) -> ApiError:
    if getattr(error, "compensation_recovery_flushed", False):
        # The HTTP error response would otherwise roll back the recovery point.
        session.commit()
    return map_bpmn_error(error)


def _instance_status_value(status: object) -> str:
    value = getattr(status, "value", status)
    return str(value)


def _workflow_task_exception_context(exc: Exception) -> tuple[Any, Any] | None:
    """Return a valid Spiff task/task-spec pair for its workflow wrapper.

    The host must not import SpiffWorkflow internals, so identify the wrapper
    by its fully qualified defining module and expected context shape. This
    keeps unrelated exceptions with a ``task`` attribute from being treated as
    committed script-task failures.
    """
    exception_type = type(exc)
    if (
        exception_type.__module__ != _SPIFF_WORKFLOW_TASK_EXCEPTION_MODULE
        or exception_type.__name__ != "WorkflowTaskException"
    ):
        return None

    task = getattr(exc, "task", None)
    task_spec = getattr(task, "task_spec", None)
    task_id = getattr(task, "id", None)
    # Spiff's Task.id is a UUID; callers use str(task.id) as the task guid.
    if task is None or task_spec is None or not task_id:
        return None
    if not (getattr(task_spec, "bpmn_name", None) or getattr(task_spec, "name", None)):
        return None
    return task, task_spec


def _iso_datetime(value: datetime | None) -> str | None:
    """Serialize a core timestamp as an explicit UTC ISO-8601 value."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _iso_epoch(seconds: float | None) -> str | None:
    """Serialize an epoch-seconds stamp (e.g. Spiff ``last_state_change``) like ``_iso_datetime``."""
    return _iso_datetime(datetime.fromtimestamp(seconds, timezone.utc)) if seconds is not None else None


def _event_category(event: Any) -> str | None:
    """Return the persisted category, deriving it for pre-category rows."""
    category = getattr(event, "category", None)
    if category is not None:
        return str(getattr(category, "value", category))
    return _category_for_event_type(event.event_type)


def _category_for_event_type(event_type: str) -> str | None:
    from m8flow_core.models.process_instance_event import event_category_for_type

    try:
        return event_category_for_type(event_type).value
    except ValueError:
        # Preserve the event row for compatibility if an older/custom event
        # value cannot be classified by the core enum.
        return None


def _emit_process_instance_terminal_log(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> str | None:
    """Log duration when an instance has reached a terminal status.

    Used by Grafana Application Metrics (`process instance completed`).
    Returns the status string when a line was emitted, else None.
    """
    instance = session.get(ProcessInstanceModel, process_instance_id)
    if instance is None or instance.m8f_tenant_id != tenant_id:
        return None
    status = _instance_status_value(instance.status)
    if status not in _TERMINAL_INSTANCE_STATUSES:
        return None
    start = instance.started_at
    end = instance.ended_at or datetime.now(timezone.utc)
    duration_seconds = None
    if start is not None:
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        duration_seconds = max(0.0, (end - start).total_seconds())
    LOGGER.info(
        "process instance completed",
        extra={
            "m8flow_tenant_id": sanitize_log_value(tenant_id),
            "process_instance_id": instance.id,
            "process_instance_status": status,
            "duration_seconds": duration_seconds,
            "process_model_identifier": instance.process_model_identifier,
        },
    )
    return status


def _reject_task_write_if_instance_suspended(
    session: Session, *, tenant_id: str, work_item_id: int, action: str
) -> None:
    """Host guard: core claim/complete do not check instance status, so a
    suspended instance would still accept a human-task submit."""
    task = session.get(WorkItemModel, work_item_id)
    if task is None or task.m8f_tenant_id != tenant_id:
        return
    instance = session.get(ProcessInstanceModel, task.process_instance_id)
    if instance is not None and instance.status == ProcessInstanceStatus.suspended.value:
        raise InvalidStateError(f"Cannot {action} a task on a suspended process instance")


# Flag ExternalFormService.submit() sets on the request so that the external-form
# submission is the ONLY path allowed to complete a user task carrying externalFormUrl.
EXTERNAL_FORM_COMPLETION_FLAG = "_m8flow_external_form_completion"


def _reject_in_app_completion_of_external_form_task(
    session: Session, *, tenant_id: str, work_item_id: int
) -> None:
    """Host guard: while a secure link is open for a task whose modeler marked it
    `externalFormUrl`, the task is completed by its recipient through that link, and by
    nothing else. With no open link (no potential owner had an email, or every link
    expired) nobody can finish it that way, so it completes in the app as usual.

    Without this, the in-app task page (or any other caller of `complete`) could finish
    the task on the recipient's behalf, which defeats the point of issuing a per-recipient
    link and silently strands the tracking row. The external path is recognised by the
    flag `ExternalFormService.submit` sets on the request; a caller with no request
    context is never that path.

    Fails open on an unreadable task definition: a lookup problem must not block ordinary
    task completion, and a task with no readable extensions has no externalFormUrl to
    enforce anyway.
    """
    from flask import g, has_request_context

    if has_request_context() and bool(getattr(g, EXTERNAL_FORM_COMPLETION_FLAG, False)):
        return

    task = session.get(WorkItemModel, work_item_id)
    if task is None or task.m8f_tenant_id != tenant_id:
        return
    try:
        from m8flow_backend.services.external_form_service import external_form_url_for_task

        is_external_form = bool(external_form_url_for_task(task))
    except Exception:
        LOGGER.warning(
            "external-form guard: could not inspect work item %s; allowing completion",
            work_item_id,
            exc_info=True,
        )
        return

    if not is_external_form:
        return

    # Block only while a secure link can still finish the task. With none open, blocking
    # would strand it with no way to complete.
    from m8flow_backend.models.external_form_request import OPEN_STATUSES, ExternalFormRequestModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    # When the latest ownership change was a handoff, only the new owner's link
    # can complete the task. An ordinary claim keeps the existing secure-link rule.
    latest_ownership_event = session.scalar(
        select(ProcessInstanceEventModel.event_type)
        .where(
            ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
            ProcessInstanceEventModel.process_instance_id == task.process_instance_id,
            ProcessInstanceEventModel.task_guid == task.task_guid,
            ProcessInstanceEventModel.event_type.in_(
                ("task_claimed", "task_unclaimed", "task_reassigned", "task_taken_over")
            ),
        )
        .order_by(ProcessInstanceEventModel.occurred_at.desc(), ProcessInstanceEventModel.id.desc())
        .limit(1)
    )
    current_handoff = task.actual_owner_id is not None and latest_ownership_event in {
        "task_reassigned", "task_taken_over",
    }
    open_requests = (
        session.query(ExternalFormRequestModel.id)
        .filter(
            ExternalFormRequestModel.m8f_tenant_id == tenant_id,
            ExternalFormRequestModel.process_instance_id == task.process_instance_id,
            ExternalFormRequestModel.task_guid == task.task_guid,
            ExternalFormRequestModel.status.in_(OPEN_STATUSES),
            or_(
                ExternalFormRequestModel.expires_at_in_seconds.is_(None),
                ExternalFormRequestModel.expires_at_in_seconds > int(time.time()),
            ),
        )
    )
    if current_handoff:
        open_requests = open_requests.filter(ExternalFormRequestModel.recipient_user_id == task.actual_owner_id)
    link_open = open_requests.first() is not None
    if not link_open:
        LOGGER.info(
            "external-form guard: work item %s has no open secure link; allowing in-app completion",
            work_item_id,
        )
        return

    LOGGER.info(
        "external-form guard: blocked in-app completion of external-form task %s",
        work_item_id,
    )
    raise ApiError(
        "external_form_task_not_completable_in_app",
        (
            "This task is completed through its external form and cannot be completed here."
            " It stays open until the recipient submits the secure link."
        ),
        409,
    )


def _acting_tenant_membership(session: Session, *, tenant_id: str, user_id: int):
    """Scope a super-admin into `tenant_id` for the duration of one core command.

    m8flow-core guards every write command with
    `ensure_user_belongs_to_tenant`, which sits above core's
    authorization-policy seam and so is unreachable by
    `HostAuthorizationPolicy` (that seam already allows super-admins for the
    RBAC guard immediately after). Without this, a super-admin acting in a
    tenant they did not log into gets "User N does not belong to tenant X".

    A no-op for everyone else -- see
    `identity.super_admin_tenant_membership` for why nothing is persisted.
    """
    from m8flow_backend.identity import super_admin_tenant_membership
    from m8flow_core.models.user import UserModel

    return super_admin_tenant_membership(
        session, user=session.get(UserModel, user_id), tenant_id=tenant_id
    )


def correlate_message(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    message_name: str,
    delivery_id: str,
    payload: dict[str, Any],
    process_definition_id: int | None = None,
    process_instance_id: int | None = None,
    collaboration_correlation_key: str | None = None,
) -> api.MessageDeliveryReceiptModel:
    selectors = {}
    if collaboration_correlation_key is not None:
        if not hasattr(api.CorrelateMessageCommand, "collaboration_correlation_key"):
            raise ApiError("unsupported_bpmn", "The installed core does not support collaboration correlation.", 400)
        selectors["collaboration_correlation_key"] = collaboration_correlation_key
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            return api.execute_command(
                session,
                api.CorrelateMessageCommand(
                    tenant_id=tenant_id,
                    message_name=message_name,
                    user_id=user_id,
                    delivery_id=delivery_id,
                    payload=payload,
                    process_definition_id=process_definition_id,
                    process_instance_id=process_instance_id,
                    **selectors,
                ),
            )
    except api.AmbiguousMessageCorrelationError as exc:
        raise ApiError("ambiguous_message_correlation", str(exc), 409) from exc
    except api.MessageDeliveryConflictError as exc:
        raise ApiError("message_delivery_conflict", str(exc), 409) from exc
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def _core_facts(function: Callable[..., Any], session: Session, **kwargs: Any) -> Any:
    try:
        return function(session, **kwargs)
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def write_process_model_facts(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    process_model_identifier: str,
    values: dict[str, Any],
    key: str | None = None,
    delivery_id: str | None = None,
) -> api.FactWriteResult:
    """Save pushed facts; core queues a start for each condition that turns true."""
    return _core_facts(
        api.write_process_model_facts,
        session,
        tenant_id=tenant_id,
        process_model_identifier=process_model_identifier,
        values=values,
        key=key,
        delivery_id=delivery_id,
        source="push",
        source_ref=str(user_id),
    )


def list_process_model_facts(session: Session, **kwargs: Any) -> list:
    return _core_facts(api.list_process_model_facts, session, **kwargs)


def list_process_model_fact_log(session: Session, **kwargs: Any) -> list:
    return _core_facts(api.list_process_model_fact_log, session, **kwargs)


def list_conditional_starts(session: Session, **kwargs: Any) -> list:
    return _core_facts(api.list_conditional_starts, session, **kwargs)


def list_fact_sources(session: Session, **kwargs: Any) -> list:
    return _core_facts(api.list_fact_sources, session, **kwargs)


def save_fact_source(session: Session, **kwargs: Any):
    return _core_facts(api.save_fact_source, session, **kwargs)


def delete_fact_source(session: Session, **kwargs: Any) -> None:
    _core_facts(api.delete_fact_source, session, **kwargs)


def import_definition(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    bpmn_identifier: str,
    source_bpmn_xml: str,
    source_dmn_xml: str | None = None,
    bpmn_name: str | None = None,
    properties_json: dict[str, Any] | None = None,
    process_xml_digest: str | None = None,
    version_reference: str | None = None,
    membership_already_scoped: bool = False,
) -> Any:
    try:
        with (
            nullcontext() if membership_already_scoped
            else _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id)
        ):
            return api.execute_command(
                session,
                api.ImportBpmnProcessDefinitionCommand(
                    tenant_id=tenant_id,
                    bpmn_identifier=bpmn_identifier,
                    user_id=user_id,
                    source_bpmn_xml=source_bpmn_xml,
                    source_dmn_xml=source_dmn_xml,
                    bpmn_name=bpmn_name,
                    properties_json=properties_json,
                    process_xml_digest=process_xml_digest,
                    bpmn_version_control_type="m8flow_release" if version_reference else None,
                    bpmn_version_control_identifier=version_reference,
                ),
            )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc

# ``timer_start_occurrence`` is a newer scheduler job type. Keep cleanup
# compatible with core releases that do not define it and with persisted rows
# created by releases that do.
_TIMER_START_OCCURRENCE_JOB_TYPE = getattr(
    SchedulerJobType, "timer_start_occurrence", None
)
_TIMER_START_JOB_TYPES = (
    SchedulerJobType.timer_start.value,
    _TIMER_START_OCCURRENCE_JOB_TYPE.value
    if _TIMER_START_OCCURRENCE_JOB_TYPE is not None
    else "timer_start_occurrence",
)


def reconcile_process_model_timer_starts(
    session: Session,
    *,
    tenant_id: str,
    process_model_identifier: str,
    status: str,
    user_id: int,
    active_definition_id: int | None = None,
    tenant_lock_held: bool = False,
) -> None:
    """Keep core timer and signal starts aligned with the catalog's deployed state.

    Core owns BPMN parsing, timer evaluation, and scheduler execution. The host
    owns the catalog lifecycle, so it removes jobs for draft/paused models and
    retains jobs only for the current imported definition while published.
    When called during publication without an active definition, sync the
    current primary BPMN through core before retiring historical definitions.
    Reuse an unchanged definition when it already owns an active timer job.
    Signal starts follow every deployed BPMN file in the published release.
    Callers that acquire the tenant lock before importing a definition must
    pass ``tenant_lock_held=True``; otherwise this function acquires it. The
    import and reconciliation must remain in the same locked transaction.
    """
    from m8flow_backend import catalog
    from m8flow_backend.catalog import versions

    # Use the same transaction-scoped tenant lock as catalog mutations and
    # PostgreSQL scheduler polling. A second publish reconciliation must see
    # the first one's committed timer job before deciding to import BPMN.
    if not tenant_lock_held:
        versions.lock_tenant(session, tenant_id)

    if status == catalog.PROCESS_MODEL_STATUS_PUBLISHED and active_definition_id is None:
        files = catalog.list_model_files(
            tenant_id=tenant_id,
            process_model_identifier=process_model_identifier,
        )
        primary_bpmn = next(
            (
                row["name"]
                for row in files
                if row.get("primary") and str(row.get("name", "")).lower().endswith(".bpmn")
            ),
            None,
        )
        if primary_bpmn is None:
            primary_bpmn = next(
                (
                    row["name"]
                    for row in files
                    if str(row.get("name", "")).lower().endswith(".bpmn")
                ),
                None,
            )
        if primary_bpmn is None:
            raise ApiError(
                "process_model_primary_file_not_set",
                "The published process model has no BPMN file.",
                400,
            )
        source_bpmn_xml = catalog.read_model_file(
            tenant_id=tenant_id,
            process_model_identifier=process_model_identifier,
            file_name=primary_bpmn,
        )
        if source_bpmn_xml is None:
            raise ApiError("not_found", "Process model BPMN file not found", 404)
        try:
            bpmn_text = source_bpmn_xml.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError("invalid_file_content", "BPMN file is not valid UTF-8", 400) from exc
        source_dmn_xml = catalog.model_dmn_xml(
            tenant_id=tenant_id,
            process_model_identifier=process_model_identifier,
            bpmn_xml=bpmn_text,
        )
        # A repeated publish/reconcile for an unchanged recurring timer must
        # not import another process definition and reset its next-fire time.
        # Draft/paused definitions have had their timer jobs removed, so they
        # are deliberately re-imported when publishing or resuming.
        candidates = list(
            session.scalars(
                select(BpmnProcessDefinitionModel)
                .where(
                    BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
                    BpmnProcessDefinitionModel.properties_json[
                        PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
                    ].as_string()
                    == process_model_identifier,
                )
                .order_by(BpmnProcessDefinitionModel.id.desc())
            ).all()
        )
        matching_definition = next(
            (
                row
                for row in candidates
                if _same_definition_sources(row, bpmn_text, source_dmn_xml)
            ),
            None,
        )
        if matching_definition is not None:
            has_active_timer_job = session.scalar(
                select(SchedulerJobModel.id)
                .where(
                    SchedulerJobModel.m8f_tenant_id == tenant_id,
                    SchedulerJobModel.bpmn_process_definition_id == matching_definition.id,
                    SchedulerJobModel.job_type.in_(_TIMER_START_JOB_TYPES),
                )
                .limit(1)
            ) is not None
            if has_active_timer_job:
                active_definition_id = matching_definition.id

        if active_definition_id is None:
            definition = import_definition(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                bpmn_identifier=process_model_identifier,
                source_bpmn_xml=bpmn_text,
                source_dmn_xml=source_dmn_xml,
                bpmn_name=primary_bpmn,
            )
            active_definition_id = definition.id

    definition_ids = list(
        session.scalars(
            select(BpmnProcessDefinitionModel.id).where(
                BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
                BpmnProcessDefinitionModel.properties_json[
                    PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
                ].as_string()
                == process_model_identifier,
            )
        ).all()
    )
    if not definition_ids:
        return

    # Conditional starts watch facts only for the published definition. Core
    # starts keys whose condition is already true and keeps per-model memory.
    published = status == catalog.PROCESS_MODEL_STATUS_PUBLISHED
    api.reconcile_conditional_starts(
        session,
        tenant_id=tenant_id,
        process_model_identifier=process_model_identifier,
        active_definition_ids=[active_definition_id] if published and active_definition_id is not None else [],
    )

    jobs_to_remove = delete(SchedulerJobModel).where(
        SchedulerJobModel.m8f_tenant_id == tenant_id,
        SchedulerJobModel.bpmn_process_definition_id.in_(definition_ids),
        SchedulerJobModel.job_type.in_(_TIMER_START_JOB_TYPES),
    )
    active_signal_definition_ids: set[int] = set()
    if status == catalog.PROCESS_MODEL_STATUS_PUBLISHED:
        if active_definition_id is None:
            return
        jobs_to_remove = jobs_to_remove.where(
            SchedulerJobModel.bpmn_process_definition_id != active_definition_id
        )
        active_signal_definition_ids = _published_signal_start_definition_ids(
            session,
            tenant_id=tenant_id,
            model_id=process_model_identifier,
            legacy_definition_id=active_definition_id,
        )
    session.execute(jobs_to_remove)
    _sync_model_signal_starts(
        session, tenant_id=tenant_id, model_id=process_model_identifier,
        active_definition_ids=active_signal_definition_ids,
    )


def _published_signal_start_definition_ids(
    session: Session, *, tenant_id: str, model_id: str, legacy_definition_id: int,
) -> set[int]:
    from m8flow_backend.catalog import PROCESS_MODEL_STATUS_PUBLISHED, versioned, versions

    model = versions.write_state(session, tenant_id, model_id)
    if model is None:
        return {legacy_definition_id}
    if model.deleted or model.status != PROCESS_MODEL_STATUS_PUBLISHED:
        return set()

    release = versions.release(session, model, model.latest_version)
    if release is None:
        raise ApiError("published_release_not_found", "The published process model has no release to reconcile.", 500)
    bpmn_names = versions.bpmn_names(release.contents)
    digests = [versions.definition_digest(release, name) for name in bpmn_names]
    definitions = select(BpmnProcessDefinitionModel.id).where(
        BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
        BpmnProcessDefinitionModel.properties_json[PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY].as_string() == model_id,
    )
    definition_ids = set(session.scalars(definitions.where(
        BpmnProcessDefinitionModel.process_xml_digest.in_(digests),
    )))
    if digests and len(definition_ids) == len(digests):
        return definition_ids
    if release.published_at is None:
        # An imported legacy baseline can be published before its release is deployed.
        return definition_ids or {legacy_definition_id}

    reference = versions.definition_reference(release)
    LOGGER.warning(
        "Matched %s of %s BPMN definition digests for published release %s of %s in tenant %s during Signal Start reconciliation",
        len(definition_ids), len(digests), reference, sanitize_log_value(model_id), sanitize_log_value(tenant_id),
    )
    definition_ids.update(session.scalars(definitions.where(
        BpmnProcessDefinitionModel.bpmn_version_control_type == "m8flow_release",
        BpmnProcessDefinitionModel.bpmn_version_control_identifier == reference,
    )))
    if bpmn_names and len(definition_ids) == len(bpmn_names):
        return definition_ids

    # The timer definition may come from the working draft. Reuse it only if
    # it represents the entire published release and its sources still match.
    if len(bpmn_names) == 1:
        legacy = session.scalar(definitions.with_only_columns(BpmnProcessDefinitionModel).where(
            BpmnProcessDefinitionModel.id == legacy_definition_id,
        ))
        xml = versioned.bpmn_xml(release.contents, bpmn_names[0])
        if legacy is not None and _same_definition_sources(legacy, xml, versioned.dmn_xml(release.contents, xml)):
            return {legacy_definition_id}
    raise ApiError("published_definition_not_found", "Could not resolve the published BPMN definitions for Signal Starts.", 500)


def _sync_model_signal_starts(
    session: Session, *, tenant_id: str, model_id: str, active_definition_ids: set[int],
) -> None:
    from m8flow_backend.catalog import versions

    # Keep core's registry refresh from reactivating an inactive catalog release.
    if versions.state(session, tenant_id, model_id) is not None:
        for definition in _model_definitions(session, tenant_id=tenant_id, model_id=model_id):
            properties = definition.properties_json or {}
            if not properties.get(MANAGED_SIGNAL_STARTS):
                definition.properties_json = {**properties, MANAGED_SIGNAL_STARTS: True}

    # Core imports choose one definition per model. A host release can contain
    # several BPMN files. Changing eligibility preserves previously queued deliveries.
    for subscription in session.scalars(select(SignalSubscriptionModel).where(
        SignalSubscriptionModel.m8f_tenant_id == tenant_id,
        SignalSubscriptionModel.process_model_identifier == model_id,
        SignalSubscriptionModel.kind == "start",
    )):
        subscription.active = subscription.definition_id in active_definition_ids
    session.flush()


def _model_definitions(session: Session, *, tenant_id: str, model_id: str):
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    query = select(BpmnProcessDefinitionModel).where(BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id)
    return [row for row in session.scalars(query) if row.process_model_identifier == model_id]


def _timer_start_jobs(session: Session, *, tenant_id: str, definition_ids: set[int]):
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    return list(session.scalars(select(SchedulerJobModel).where(
        SchedulerJobModel.m8f_tenant_id == tenant_id,
        SchedulerJobModel.job_type.in_(_TIMER_START_JOB_TYPES),
        SchedulerJobModel.bpmn_process_definition_id.in_(definition_ids),
    ))) if definition_ids else []


def deploy_release(
    session: Session, *, entry, user_id: int, resume: bool = False, bootstrap: bool = False,
) -> None:
    from m8flow_backend.catalog import versions, versioned

    tenant_id, model_id = entry.m8f_tenant_id, entry.model_id
    reference = versions.definition_reference(entry)
    existing = _model_definitions(session, tenant_id=tenant_id, model_id=model_id)
    jobs = _timer_start_jobs(session, tenant_id=tenant_id, definition_ids={row.id for row in existing})
    current_ids = set()
    for name in versions.bpmn_names(entry.contents):
        xml = versioned.bpmn_xml(entry.contents, name)
        # A start's bootstrap deploys an existing release; publish and resume are authoring.
        authoring = resume or not bootstrap
        root = versioned.validate_bpmn(xml, authoring=authoring)
        if authoring:
            _reject_conditional_start_calls(root)
        dmn = versioned.dmn_xml(entry.contents, xml)
        digest = versions.definition_digest(entry, name)
        previous = next((row for row in existing if row.process_xml_digest == digest), None)
        if previous is not None and not resume:
            current_ids.add(previous.id)
            continue
        legacy = next((
            row for row in existing
            if row.bpmn_version_control_type != "m8flow_release"
            and _same_definition_sources(row, xml, dmn)
        ), None) if bootstrap else None
        scope = _StartImportPolicy() if bootstrap else None
        try:
            with api.authorization_policy_scope(scope) if scope else nullcontext():
                definition = import_definition(
                    session, tenant_id=tenant_id, user_id=user_id, bpmn_identifier=model_id,
                    source_bpmn_xml=xml, source_dmn_xml=dmn, bpmn_name=name,
                    process_xml_digest=digest, version_reference=reference,
                    membership_already_scoped=True,
                )
        except Exception as exc:
            if type(exc).__module__.split(".", 1)[0] == "SpiffWorkflow":
                raise ApiError("invalid_process_model", f"This process model cannot be published: {exc}", 422) from exc
            raise
        current_ids.add(definition.id)
        if legacy is not None:
            old_jobs = {
                job.job_key.partition("|q:")[2]: job for job in jobs
                if job.bpmn_process_definition_id == legacy.id
            }
            for job in _timer_start_jobs(session, tenant_id=tenant_id, definition_ids={definition.id}):
                old = old_jobs.get(job.job_key.partition("|q:")[2])
                if old is None:
                    session.delete(job)
                else:
                    job.run_at = old.run_at
                    job.payload_json = old.payload_json
                    job.created_at = old.created_at
    for job in jobs:
        if job.bpmn_process_definition_id not in current_ids:
            session.delete(job)
    _sync_model_signal_starts(session, tenant_id=tenant_id, model_id=model_id, active_definition_ids=current_ids)
    session.flush()
    # Like timer starts, every BPMN file of the release watches facts.
    api.reconcile_conditional_starts(
        session, tenant_id=tenant_id, process_model_identifier=model_id, active_definition_ids=sorted(current_ids),
    )


def _reject_conditional_start_calls(root) -> None:
    """Refuse a conditional start on a process that contains a Call Activity.

    Core's scheduler starts these instances without a Call Activity resolver,
    so every start would fail.
    ponytail: drop once core's scheduler run accepts a resolver.
    """
    bpmn = f"{{{_BPMN_MODEL_NS}}}"
    for process in root.iter(f"{bpmn}process"):
        call = next(process.iter(f"{bpmn}callActivity"), None)
        if call is None:
            continue
        for start in process.findall(f"{bpmn}startEvent"):
            if start.find(f"{bpmn}conditionalEventDefinition") is not None:
                raise ApiError(
                    "unsupported_bpmn",
                    f"Conditional start event '{start.get('id')}' can't start process '{process.get('id')}' "
                    f"because it contains Call Activity '{call.get('id')}'. "
                    "Conditional starts don't support Call Activities yet.",
                    400,
                )


def _same_definition_sources(definition, bpmn: str, dmn: str | None) -> bool:
    def normalize(source: str | None) -> str | None:
        return source.replace("\r\n", "\n") if source is not None else None

    return (
        normalize(definition.source_bpmn_xml) == normalize(bpmn)
        and normalize(definition.source_dmn_xml) == normalize(dmn)
    )


def disable_model_start_events(session: Session, *, tenant_id: str, model_id: str) -> None:
    """Disable new timer and signal starts; retain running instances and captured deliveries."""
    definitions = _model_definitions(session, tenant_id=tenant_id, model_id=model_id)
    for job in _timer_start_jobs(session, tenant_id=tenant_id, definition_ids={row.id for row in definitions}):
        session.delete(job)
    _sync_model_signal_starts(session, tenant_id=tenant_id, model_id=model_id, active_definition_ids=set())
    session.flush()
    # A paused or deleted model stops watching facts and drops queued starts.
    api.reconcile_conditional_starts(
        session, tenant_id=tenant_id, process_model_identifier=model_id, active_definition_ids=[],
    )


def forget_model_facts(session: Session, *, tenant_id: str, model_id: str) -> None:
    """Drop a deleted model's fact sources, facts and start memory.

    Otherwise its sources keep polling, and a new model at the same path
    inherits facts and results it never had. The fact log stays as history,
    without delivery ids, so a sender can use them again for the new model.
    Call after ``disable_model_start_events``: it finds queued starts by their
    start memory.
    """
    from m8flow_core.models.conditional_starts import (
        ConditionalStartStateModel,
        ProcessModelFactLogModel,
        ProcessModelFactModel,
    )

    for source in list_fact_sources(session, tenant_id=tenant_id, process_model_identifier=model_id):
        delete_fact_source(session, tenant_id=tenant_id, process_model_identifier=model_id, name=source.name)
    for row in (ProcessModelFactModel, ConditionalStartStateModel):
        session.execute(delete(row).where(row.m8f_tenant_id == tenant_id, row.process_model_identifier == model_id))
    session.execute(
        update(ProcessModelFactLogModel)
        .where(
            ProcessModelFactLogModel.m8f_tenant_id == tenant_id,
            ProcessModelFactLogModel.process_model_identifier == model_id,
        )
        .values(delivery_id=None)
    )


def backfill_signal_starts(session: Session, *, tenant_id: str) -> None:
    """Register published releases imported before hosted Signal Starts."""
    from m8flow_backend.catalog import versioned, versions
    from m8flow_backend.identity import ensure_user

    if not hasattr(api, "reconcile_signal_start_definitions"):
        return
    versions.lock_tenant(session, tenant_id)
    for model in versions.states(session, tenant_id):
        if model.deleted or model.status != "published":
            _sync_model_signal_starts(session, tenant_id=tenant_id, model_id=model.model_id, active_definition_ids=set())
            continue
        entry = versions.release(session, model, model.latest_version)
        if entry is None:
            continue
        definitions = {
            row.process_xml_digest: row.id
            for row in _model_definitions(session, tenant_id=tenant_id, model_id=model.model_id)
        }
        names = [
            name for name in versions.bpmn_names(entry.contents)
            if "signalEventDefinition" in versioned.bpmn_xml(entry.contents, name)
        ]
        digests = {versions.definition_digest(entry, name) for name in names}
        if digests <= definitions.keys():
            active_ids = {definitions[digest] for digest in digests}
            # The core reconciliation API retires captured deliveries for omitted
            # definitions. Keep those definitions registered during backfill,
            # then apply catalog eligibility without retiring their deliveries.
            captured_ids = set(session.scalars(select(SignalSubscriptionModel.definition_id).where(
                SignalSubscriptionModel.m8f_tenant_id == tenant_id,
                SignalSubscriptionModel.process_model_identifier == model.model_id,
                SignalSubscriptionModel.kind == "start",
            )))
            api.reconcile_signal_start_definitions(
                session, tenant_id=tenant_id, process_model_identifier=model.model_id,
                definition_ids=active_ids | captured_ids,
            )
            _sync_model_signal_starts(
                session, tenant_id=tenant_id, model_id=model.model_id, active_definition_ids=active_ids,
            )
            continue
        actor = ensure_user(
            session,
            username=f"__m8f_catalog_deploy__:{tenant_id}",
            service=f"m8flow/realms/{tenant_id}",
            service_id="__m8f_catalog_deploy__",
        )
        with api.authorization_policy_scope(_StartImportPolicy()):
            deploy_release(session, entry=entry, user_id=actor.id, bootstrap=entry.published_at is None)


def run_signal_jobs(session: Session, *, tenant_id: str, now: datetime, limit: int) -> int:
    from m8flow_backend.catalog import versions

    if not hasattr(api, "reconcile_signal_start_definitions"):
        return 0
    versions.lock_tenant(session, tenant_id)
    deliveries = api.run_signal_deliveries(
        session, tenant_id=tenant_id, now=now, limit=limit,
        call_activity_resolver=_call_activity_resolver(session, record_resolved_releases=True),
    )
    for delivery in deliveries:
        if delivery.status == "pending" and delivery.last_error:
            LOGGER.warning("Signal delivery %s in tenant %s will be retried", delivery.id, sanitize_log_value(tenant_id))
    return len(deliveries)


def _require_startable_status(*, tenant_id: str, process_model_identifier: str) -> None:
    """Only published models start instances.

    Guarding here rather than in the route means the designer Start button,
    the thin POST /v1.0/process-instances, and MCP all hit the same rule.
    `catalog` imports this module, so the import is deferred to the call to
    keep the cycle from closing at import time.
    """
    from m8flow_backend import catalog

    status = catalog.process_model_status(
        tenant_id=tenant_id, process_model_identifier=process_model_identifier
    )
    if status not in catalog.PROCESS_MODEL_STARTABLE_STATUSES:
        raise ApiError(
            "process_model_not_startable",
            f"Process model is {status} and cannot be started. Publish it first.",
            409,
        )


def _emit_external_form_requests(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> None:
    """Notify recipients of any external-form task this write left ready.

    Best-effort: the notification path must never break the workflow write that
    triggered it. `services` imports this module, so the import is deferred to
    the call to keep the cycle from closing at import time.
    """
    try:
        from m8flow_backend.services.external_form_service import ExternalFormService

        ExternalFormService.emit_requests_for_ready_tasks(
            session, tenant_id=tenant_id, process_instance_id=process_instance_id
        )
    except Exception:
        LOGGER.warning(
            "external-form notification hook failed for process instance %s",
            process_instance_id,
            exc_info=True,
        )


def _cancel_external_form_requests(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> None:
    """Retire the instance's open secure links once it is terminated.

    Best-effort like `_emit_external_form_requests`: a failure must not undo the
    terminate, and the links are refused anyway because the external-form endpoints
    re-check the task (`ExternalFormService.cancel_if_task_closed`). The SAVEPOINT
    keeps a failed update from poisoning the terminate's transaction.
    """
    try:
        from m8flow_backend.services.external_form_service import ExternalFormService

        with session.begin_nested():
            ExternalFormService.cancel_open_requests(
                session, tenant_id=tenant_id, process_instance_id=process_instance_id
            )
    except Exception:
        LOGGER.warning(
            "external-form cancel hook failed for process instance %s",
            process_instance_id,
            exc_info=True,
        )


def _model_display_name(*, tenant_id: str, process_model_identifier: str) -> str:
    """The process model's own display name (process_model.json), leaf id as fallback.

    Core names a new instance after the BPMN process element's ``name`` and falls
    back to the model *identifier* when the element is unnamed, so instances (and
    their human tasks) surfaced the id instead of the model's display name.
    Deferred import: ``catalog`` imports this module.
    """
    from m8flow_backend import catalog

    return catalog.process_model_display_name(
        tenant_id=tenant_id, process_model_identifier=process_model_identifier
    )


def _display_name_for_row(instance: ProcessInstanceModel, cache: dict[tuple[str, str], str]) -> str:
    """Read-time repair for rows stored before the start-time fix: an instance whose
    stored display name is just its model id reads the model's real display name."""
    stored = instance.process_model_display_name
    identifier = instance.process_model_identifier
    if stored and stored not in (identifier, identifier.rstrip("/").split("/")[-1]):
        return stored
    key = (instance.m8f_tenant_id, identifier)
    if key not in cache:
        try:
            cache[key] = _model_display_name(tenant_id=key[0], process_model_identifier=identifier)
        except Exception:  # noqa: BLE001 - display-only; never fail a read over it
            cache[key] = stored or identifier
    return cache[key]


def _apply_model_display_name(
    session: Session, instance: ProcessInstanceModel, *, tenant_id: str, process_model_identifier: str
) -> None:
    display_name = _model_display_name(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    if not display_name or instance.process_model_display_name == display_name:
        return
    instance.process_model_display_name = display_name
    session.flush()


def _call_activity_definition_index(session: Session, *, tenant_id: str) -> _CallActivityDefinitionIndex:
    """Cached process-id index for one tenant's stored BPMN definitions."""
    from defusedxml import ElementTree as SafeElementTree
    from defusedxml.ElementTree import ParseError as DefusedXmlParseError
    from defusedxml.common import DefusedXmlException
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    signature = tuple(
        session.execute(
            select(
                func.count(BpmnProcessDefinitionModel.id),
                func.max(BpmnProcessDefinitionModel.id),
                func.max(BpmnProcessDefinitionModel.created_at),
                func.max(BpmnProcessDefinitionModel.updated_at),
            ).where(BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id)
        ).one()
    )
    cache_key = (session.get_bind(), tenant_id)
    with _CALL_ACTIVITY_INDEX_CACHE_LOCK:
        cached = _CALL_ACTIVITY_INDEX_CACHE.get(cache_key)
        if cached is not None and cached[0] == signature:
            _CALL_ACTIVITY_INDEX_CACHE.move_to_end(cache_key)
            return cached[1]

    definitions = session.scalars(
        select(BpmnProcessDefinitionModel)
        .where(BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id)
        .order_by(
            BpmnProcessDefinitionModel.created_at.desc().nulls_last(),
            BpmnProcessDefinitionModel.id.desc(),
        )
    ).all()
    process_id_index: dict[str, list[_CallActivityDefinitionReference]] = {}
    malformed_by_model: dict[str, _CallActivityMalformedDefinition] = {}
    for definition in definitions:
        source_bpmn_xml = definition.source_bpmn_xml
        model_identifier = definition.process_model_identifier
        if not source_bpmn_xml or not model_identifier:
            continue
        try:
            root = SafeElementTree.fromstring(source_bpmn_xml)
        except (DefusedXmlParseError, DefusedXmlException) as exc:
            malformed_by_model.setdefault(
                model_identifier,
                (model_identifier, definition.bpmn_identifier, str(exc)),
            )
            continue

        reference = (definition.id, model_identifier, definition.bpmn_identifier)
        for element in root.iter():
            if not isinstance(element.tag, str) or element.tag.rsplit("}", 1)[-1] != "process":
                continue
            process_id = element.attrib.get("id")
            if process_id:
                process_id_index.setdefault(process_id, []).append(reference)

    index: _CallActivityDefinitionIndex = (
        {process_id: tuple(references) for process_id, references in process_id_index.items()},
        tuple(malformed_by_model.values()),
    )
    with _CALL_ACTIVITY_INDEX_CACHE_LOCK:
        _CALL_ACTIVITY_INDEX_CACHE[cache_key] = (signature, index)
        _CALL_ACTIVITY_INDEX_CACHE.move_to_end(cache_key)
        while len(_CALL_ACTIVITY_INDEX_CACHE) > _CALL_ACTIVITY_INDEX_CACHE_MAX_ENTRIES:
            _CALL_ACTIVITY_INDEX_CACHE.popitem(last=False)
    return index


def _call_activity_resolver(
    session: Session, *, definitions: bool = False,
    resolved_releases: dict[str, dict[str, str]] | None = None,
    record_resolved_releases: bool = False,
):
    """Resolve called BPMN processes from definitions owned by the same tenant.

    ``calledElement`` is a BPMN process id, while M8Flow stores definitions by
    process-model identifier. The tenant-scoped parsed index is cached by its
    database definition signature, so ordinary starts do not reparse every
    stored BPMN document.

    ``definitions=True`` returns the matched ``BpmnProcessDefinitionModel``
    instead of core's ``CallActivityDefinition`` (the instance diagram needs
    the child's process model identifier).

    Signal deliveries create their parent instances inside a core savepoint.
    Record their called releases in that transaction so failed deliveries roll
    back both the instance and the release snapshot.
    """
    from m8flow_core.errors import CallActivityResolutionError
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.services.call_activities import CallActivityDefinition
    from m8flow_backend import catalog
    from m8flow_backend.catalog import versioned, versions

    published_by_tenant: dict[str, tuple[set[str], dict[str, list[Any]]]] = {}

    def resolve_definition(context):
        if not context.tenant_id or not context.called_element:
            raise CallActivityResolutionError("Call activity is missing tenant or calledElement context")

        process_id_index, malformed_definitions = _call_activity_definition_index(
            session, tenant_id=context.tenant_id
        )
        status_by_model_identifier = {}
        matches_by_model_identifier = {}
        if context.tenant_id not in published_by_tenant:
            managed = versions.states(session, context.tenant_id)
            published_index: dict[str, list[Any]] = {}
            for model in managed:
                if model.deleted or model.status != "published":
                    continue
                entry = versions.release(session, model, model.latest_version)
                for name in versions.bpmn_names(entry.contents):
                    try:
                        xml = versioned.bpmn_xml(entry.contents, name)
                        root = versioned.validate_bpmn(xml, authoring=False)
                    except ApiError:
                        # A legacy model may already contain an invalid BPMN file.
                        continue
                    for element in root:
                        if catalog._xml_local_name(element.tag) == "process" and element.get("id"):
                            published_index.setdefault(element.get("id"), []).append((entry, name, xml))
            published_by_tenant[context.tenant_id] = ({model.model_id for model in managed}, published_index)
        managed_models, published_index = published_by_tenant[context.tenant_id]
        for entry, name, xml in published_index.get(context.called_element, ()):
            if entry.model_id in matches_by_model_identifier:
                raise CallActivityResolutionError(f"More than one published BPMN file defines {context.called_element!r}")
            matches_by_model_identifier[entry.model_id] = SimpleNamespace(
                process_model_identifier=entry.model_id, source_bpmn_xml=xml,
                source_dmn_xml=versioned.dmn_xml(entry.contents, xml),
                release_reference=versions.definition_reference(entry), file_name=name,
            )

        def model_status(model_identifier: str) -> str:
            if model_identifier not in status_by_model_identifier:
                status_by_model_identifier[model_identifier] = catalog.process_model_status(
                    tenant_id=context.tenant_id,
                    process_model_identifier=model_identifier,
                )
            return status_by_model_identifier[model_identifier]

        malformed_published_definitions = []
        for model_identifier, bpmn_identifier, parse_error in malformed_definitions:
            if model_identifier in managed_models:
                continue
            try:
                status = model_status(model_identifier)
            except ApiError:
                # A stale malformed row without catalog metadata cannot be
                # considered a published candidate.
                continue
            if status != catalog.PROCESS_MODEL_STATUS_PUBLISHED:
                continue
            definition_identifier = sanitize_log_value(bpmn_identifier)
            model_identifier_for_log = sanitize_log_value(model_identifier)
            LOGGER.warning(
                "Published BPMN definition %s for process model %s could not be parsed "
                "while resolving call activity",
                definition_identifier,
                model_identifier_for_log,
                extra={
                    "tenant_id": sanitize_log_value(context.tenant_id),
                    "bpmn_identifier": definition_identifier,
                    "process_model_identifier": model_identifier_for_log,
                    "called_element": sanitize_log_value(context.called_element),
                    "parse_error": sanitize_log_value(parse_error),
                },
            )
            malformed_published_definitions.append(bpmn_identifier)

        for definition_id, model_identifier, _bpmn_identifier in process_id_index.get(context.called_element, ()):
            if model_identifier in managed_models:
                continue
            try:
                status = model_status(model_identifier)
            except ApiError as exc:
                raise CallActivityResolutionError(
                    f"Could not determine publication status for child process model "
                    f"{model_identifier!r} in tenant {context.tenant_id!r}"
                ) from exc
            if status == catalog.PROCESS_MODEL_STATUS_PUBLISHED:
                # Candidates are ordered newest-first, so setdefault retains
                # the latest published revision for each logical child model.
                matches_by_model_identifier.setdefault(model_identifier, definition_id)

        if not matches_by_model_identifier:
            if malformed_published_definitions:
                identifiers = ", ".join(sorted(malformed_published_definitions))
                raise CallActivityResolutionError(
                    f"Could not confirm called process {context.called_element!r} "
                    f"in tenant {context.tenant_id!r}; published BPMN definitions "
                    f"could not be parsed: {identifiers}"
                )
            raise CallActivityResolutionError(
                f"No published child process {context.called_element!r} was found "
                f"in tenant {context.tenant_id!r}"
            )
        if len(matches_by_model_identifier) > 1:
            raise CallActivityResolutionError(
                f"More than one published child process {context.called_element!r} "
                f"was found in tenant {context.tenant_id!r}"
            )

        definition_id = next(iter(matches_by_model_identifier.values()))
        if not isinstance(definition_id, int):
            return definition_id
        definition = session.get(BpmnProcessDefinitionModel, definition_id)
        if definition is None:
            raise CallActivityResolutionError(
                f"Published child process {context.called_element!r} changed while resolving "
                f"tenant {context.tenant_id!r}"
            )
        return definition

    def resolve(context):
        definition = resolve_definition(context)
        if getattr(definition, "release_reference", None):
            release = {
                "model_id": definition.process_model_identifier,
                "reference": definition.release_reference,
                "file_name": definition.file_name,
            }
            if resolved_releases is not None:
                resolved_releases[context.called_element] = release
            if record_resolved_releases and context.parent_process_instance_id is not None:
                key = (context.tenant_id, context.parent_process_instance_id)
                # Autoflush is disabled, so a release snapshot added by an
                # earlier call may still be pending in this delivery's savepoint.
                record = next((
                    pending for pending in session.new
                    if isinstance(pending, ProcessInstanceCalledReleases)
                    and (pending.m8f_tenant_id, pending.process_instance_id) == key
                ), None)
                if record is None:
                    record = session.get(ProcessInstanceCalledReleases, key)
                if record is None:
                    session.add(ProcessInstanceCalledReleases(
                        m8f_tenant_id=context.tenant_id,
                        process_instance_id=context.parent_process_instance_id,
                        releases={context.called_element: release},
                    ))
                else:
                    record.releases = {**record.releases, context.called_element: release}
        return CallActivityDefinition(
            process_id=context.called_element,
            bpmn_xml=definition.source_bpmn_xml,
            dmn_xml=definition.source_dmn_xml,
        )

    return resolve_definition if definitions else resolve


def start(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    process_model_identifier: str,
    summary: str | None = None,
    submission_metadata: dict[str, Any] | None = None,
    bpmn_process_id: str | None = None,
    collaboration_correlation_key: str | None = None,
) -> ProcessInstanceModel:
    """Start an instance from the current published release.

    Transaction contract: Start is not atomic with the caller's transaction.
    Core creates single-process instances in its own session and commits them
    there; collaboration instances use the caller's transaction. When an
    on-disk BPMN or imported baseline release has no runtime definition, Start
    deploys it and commits `session` before Core can see it. That commit also
    persists any caller writes staged in the same session. Route callers
    stage no writes before calling Start.
    """
    from m8flow_backend.authorization import can_start_process_model
    from m8flow_backend.catalog import versioned, versions

    if session.get_bind().dialect.name == "postgresql":
        versions.lock_tenant(session, tenant_id)
    model = versions.state(session, tenant_id, process_model_identifier)
    if model is None:
        _require_startable_status(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    else:
        if model.deleted:
            raise ApiError("not_found", "Process model not found", 404)
        if model.status != "published":
            raise ApiError("process_model_not_startable", f"Process model is {model.status} and cannot be started. Publish it first.", 409)

    # A baseline definition may be deployed and committed before Core starts
    # the instance. Check the same grant as the permission probe before that write.
    if not can_start_process_model(session, tenant_id=tenant_id, user_id=user_id, model_id=process_model_identifier):
        raise ApiError("permission_denied", "Not permitted to start this process model", 403)

    start_options = {
        field: value
        for field, value in {
            "bpmn_process_id": bpmn_process_id,
            "collaboration_correlation_key": collaboration_correlation_key,
        }.items()
        if value is not None
    }
    for field, value in start_options.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 255 or "\x00" in value:
            raise ApiError("validation_error", f"{field} must be a non-blank string of at most 255 characters", 400)

    process_id = None
    release_number = 1
    if model is None:
        definition_id = _definition_id_for_start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=process_model_identifier,
            **start_options,
        )
    else:
        entry = versions.release(session, model, model.latest_version)
        if entry is None:
            raise ApiError("stale_working_revision", "The published version changed. Try starting again.", 409)
        primary = versions.primary_bpmn(entry.contents, entry.model_id)
        if primary is None:
            raise ApiError("invalid_process_model", "Select a primary BPMN file.", 400)
        xml = versioned.bpmn_xml(entry.contents, primary)
        is_collaboration = _validate_collaboration_start(
            xml,
            bpmn_process_id=bpmn_process_id,
            collaboration_correlation_key=collaboration_correlation_key,
        )
        process_id = bpmn_process_id if is_collaboration else versioned.selected_process_id(entry.contents, entry.model_id)
        _require_manual_start(xml, bpmn_process_id=process_id if not is_collaboration else None)
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            definition_id = _published_definition_id(session, entry, user_id=user_id)
        release_number = entry.version
    if process_id is not None:
        start_options["bpmn_process_id"] = process_id
    called_releases: dict[str, dict[str, str]] = {}
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            instance = api.execute_command(
                session,
                api.InitializeProcessInstanceFromDefinitionCommand(
                    tenant_id=tenant_id,
                    bpmn_process_definition_id=definition_id,
                    process_initiator_id=user_id,
                    process_version=release_number,
                    summary=summary,
                    submission_metadata={
                        str(key): _stringify_metadata_value(value)
                        for key, value in (submission_metadata or {}).items()
                    }
                    or None,
                    started_at=datetime.now(timezone.utc),
                    call_activity_resolver=_call_activity_resolver(
                        session, resolved_releases=called_releases,
                    ),
                    **start_options,
                ),
            )
    except BpmnCoreError as exc:
        raise _map_execution_error(session, exc) from exc
    except Exception as exc:
        # SpiffWorkflow raises its own parse/validation errors that are not
        # BpmnCoreError — e.g. ValidationException "No start event found." when
        # the model's BPMN can't actually be started. Those are a problem with
        # the process model (a 4xx the caller can act on), not a host 500.
        # Detected by module rather than imported: the host must not import
        # spiffworkflow (see AGENTS.md).
        if type(exc).__module__.split(".", 1)[0] == "SpiffWorkflow":
            message = _sanitize_automatic_step_failure_detail(f"This process model cannot be started: {exc}")
            failed_instance_id = _error_instance_after_failed_start_script(
                tenant_id=tenant_id,
                user_id=user_id,
                process_model_identifier=process_model_identifier,
                exc=exc,
            )
            if failed_instance_id is not None:
                message += f" Process instance {failed_instance_id} is now in Error."
            raise ApiError(
                "invalid_process_model",
                message,
                422,
                process_instance_id=failed_instance_id,
            ) from exc
        raise
    if called_releases:
        session.add(ProcessInstanceCalledReleases(
            m8f_tenant_id=tenant_id, process_instance_id=instance.id,
            releases=called_releases,
        ))
    if model is None:
        _apply_model_display_name(
            session, instance, tenant_id=tenant_id, process_model_identifier=process_model_identifier
        )
    else:
        instance.process_model_display_name = model.display_name
        session.flush()
    record_process_instance_created(tenant_id)
    record_process_instance_active_delta(tenant_id, 1)
    _emit_external_form_requests(session, tenant_id=tenant_id, process_instance_id=instance.id)
    return instance


def _published_definition_id(session: Session, entry: ProcessModelRelease, *, user_id: int) -> int:
    """Deploy an imported baseline if needed and make it visible to Core's session."""
    from m8flow_backend.catalog import versions
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    name = versions.primary_bpmn(entry.contents, entry.model_id)
    if name is None:
        raise ApiError("invalid_process_model", "Select a primary BPMN file.", 400)
    digest = versions.definition_digest(entry, name)
    query = select(BpmnProcessDefinitionModel.id).where(
        BpmnProcessDefinitionModel.m8f_tenant_id == entry.m8f_tenant_id,
        BpmnProcessDefinitionModel.process_xml_digest == digest,
    )
    definition_id = session.scalar(query)
    if definition_id is None:
        versions.lock_tenant(session, entry.m8f_tenant_id)
        model = versions.write_state(session, entry.m8f_tenant_id, entry.model_id)
        if (
            model is None
            or model.deleted
            or model.status != "published"
            or model.generation != entry.generation
            or model.latest_version != entry.version
        ):
            raise ApiError("stale_working_revision", "The published version changed. Try starting again.", 409)
        try:
            deploy_release(session, entry=entry, user_id=user_id, bootstrap=True)
            definition_id = session.scalar(query)
            session.commit()
        except Exception:
            session.rollback()
            raise
    return definition_id


def _failed_task_process_instance_id(failed_task: Any) -> int | None:
    """The id of the instance the failed task ran in, or None.

    Core does not return it when a start fails. Its script engine for the run
    carries it; the failed task's workflow holds that engine. Read by attribute,
    as ``_workflow_task_exception_context`` does: the host must not import
    SpiffWorkflow. Without it, nothing is marked, rather than guessing.
    """
    top_workflow = getattr(getattr(failed_task, "workflow", None), "top_workflow", None)
    engine = getattr(top_workflow, "script_engine", None)
    process_instance_id = getattr(engine, "_process_instance_id", None)
    return process_instance_id if isinstance(process_instance_id, int) else None


def _error_instance_after_failed_start_script(
    *,
    tenant_id: str,
    user_id: int,
    process_model_identifier: str,
    exc: Exception,
) -> int | None:
    """Record a failed start's diagnostic and return the Error instance id.

    Core can persist the Error transition and failed-task event before raising.
    If only the initial instance was committed, complete the recovery here.
    Use an independent session to avoid committing unrelated caller work.
    """
    task_context = _workflow_task_exception_context(exc)
    if task_context is None:
        return None  # a parse/validation error: no task ran
    failed_task, failed_task_spec = task_context
    process_instance_id = _failed_task_process_instance_id(failed_task)
    if process_instance_id is None:
        # A task ran, so core created an instance: the private attribute this
        # reads has moved. Say so instead of leaving it not_started silently.
        LOGGER.warning(
            "Start of %s in tenant %s failed in a task, but the failed instance's id "
            "could not be read from core (script_engine._process_instance_id); "
            "the host cannot attach the error message to its instance",
            sanitize_log_value(process_model_identifier),
            sanitize_log_value(tenant_id),
        )
        return None
    failed_task_guid = str(failed_task.id)
    failed_task_name = (
        getattr(failed_task_spec, "bpmn_name", None)
        or getattr(failed_task_spec, "name", None)
        or "Automatic task"
    )
    core_recorded_error = False
    try:
        from m8flow_backend.db import session_scope

        with session_scope() as error_session:
            status = error_session.scalar(
                select(ProcessInstanceModel.status).where(
                    ProcessInstanceModel.id == process_instance_id,
                    ProcessInstanceModel.m8f_tenant_id == tenant_id,
                    ProcessInstanceModel.process_initiator_id == user_id,
                    ProcessInstanceModel.process_model_identifier == process_model_identifier,
                )
            )
            if status not in (ProcessInstanceStatus.not_started.value, ProcessInstanceStatus.error.value):
                return None
            core_recorded_error = status == ProcessInstanceStatus.error.value
            # Same scope as `start`'s own command: a super-admin acting in a
            # tenant they don't belong to only passes core's membership check
            # inside it, and this session opens after that scope has ended. The
            # scope commits on entry and on exit, so every recovery write goes
            # inside it as one transaction, and a failed write is rolled back
            # before the exit commit restores the temporary membership: no
            # partial Error, and no membership left behind.
            with _acting_tenant_membership(error_session, tenant_id=tenant_id, user_id=user_id):
                try:
                    if not core_recorded_error:
                        api.execute_command(
                            error_session,
                            api.ErrorProcessInstanceCommand(
                                tenant_id=tenant_id, process_instance_id=process_instance_id, user_id=user_id
                            ),
                        )
                        api.execute_command(
                            error_session,
                            api.RecordProcessInstanceEventCommand(
                                tenant_id=tenant_id,
                                process_instance_id=process_instance_id,
                                event_type="task_failed",
                                task_guid=failed_task_guid,
                                user_id=user_id,
                            ),
                        )
                    _record_process_instance_error(
                        error_session,
                        tenant_id=tenant_id,
                        process_instance_id=process_instance_id,
                        task_guid=failed_task_guid,
                        message=_sanitize_automatic_step_failure_detail(f"{failed_task_name}: {exc}"),
                    )
                    error_session.flush()
                except Exception:
                    error_session.rollback()
                    raise
    except Exception:
        # Recording must never replace the script error the caller sees.
        LOGGER.exception(
            "Failed to record the script start failure for process instance %s",
            process_instance_id,
        )
        return process_instance_id if core_recorded_error else None
    return process_instance_id


def claim(
    session: Session,
    *,
    tenant_id: str,
    work_item_id: int,
    user_id: int,
) -> WorkItemModel:
    try:
        _reject_task_write_if_instance_suspended(
            session, tenant_id=tenant_id, work_item_id=work_item_id, action="claim"
        )
        return api.execute_command(
            session,
            api.ClaimTaskCommand(
                tenant_id=tenant_id,
                work_item_id=work_item_id,
                user_id=user_id,
            ),
        )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def _record_task_completed_event_if_missing(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_guid: str,
    user_id: int,
) -> bool:
    """Record a completion event only when this task has no such event yet."""
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    already_recorded = session.scalar(
        select(
            exists().where(
                ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
                ProcessInstanceEventModel.process_instance_id == process_instance_id,
                ProcessInstanceEventModel.task_guid == task_guid,
                ProcessInstanceEventModel.event_type == "task_completed",
            )
        )
    )
    if already_recorded:
        return False

    try:
        # The partial unique index is the cross-request concurrency guard. Use
        # a savepoint so a competing insert's uniqueness violation does not
        # poison the outer task-completion transaction.
        with session.begin_nested():
            api.execute_command(
                session,
                api.RecordProcessInstanceEventCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    event_type="task_completed",
                    task_guid=task_guid,
                    user_id=user_id,
                ),
            )
    except IntegrityError:
        if session.scalar(
            select(
                exists().where(
                    ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
                    ProcessInstanceEventModel.process_instance_id == process_instance_id,
                    ProcessInstanceEventModel.task_guid == task_guid,
                    ProcessInstanceEventModel.event_type == "task_completed",
                )
            )
        ):
            return False
        raise
    return True


def _task_completion_is_established(
    session: Session,
    *,
    work_item: WorkItemModel | None,
    tenant_id: str,
    process_instance_id: int | None,
) -> bool:
    """Verify this transaction contains the completed task state to preserve."""
    if (
        work_item is None
        or work_item.m8f_tenant_id != tenant_id
        or process_instance_id is None
        or work_item.process_instance_id != process_instance_id
    ):
        return False

    try:
        # The session has autoflush off: core marked the work item completed but,
        # unlike its service-task path, nothing has flushed it before a script
        # failure, so the SELECT would read the stale row.
        session.flush()
        completed = session.scalar(
            select(WorkItemModel.completed).where(
                WorkItemModel.id == work_item.id,
                WorkItemModel.m8f_tenant_id == tenant_id,
                WorkItemModel.process_instance_id == process_instance_id,
            )
        )
    except SQLAlchemyError as exc:
        LOGGER.warning(
            "Could not verify user-task completion after automatic-step failure; preserving rollback behavior",
            extra={"exception_type": type(exc).__name__},
        )
        return False
    return completed is True


def reconcile_pending_tasks_for_user(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
) -> list[WorkItemModel]:
    """Reconcile newly synchronized lane membership with pending tasks.

    The core service adds only potential-owner rows for pending tasks whose
    lane group contains the user. It is tenant-scoped and idempotent; claiming
    the task remains a separate operation and therefore ``actual_owner_id``
    stays unset until the user explicitly claims it.
    """
    try:
        return api.assign_pending_tasks_for_user(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
        )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


@dataclass(frozen=True)
class TaskCompletionResult:
    process_instance_id: int
    status: str


def complete(
    session: Session,
    *,
    tenant_id: str,
    work_item_id: int,
    user_id: int,
    task_payload: dict[str, Any] | None = None,
) -> TaskCompletionResult:
    work_item = session.get(WorkItemModel, work_item_id)
    process_instance_id = (
        work_item.process_instance_id
        if work_item is not None and work_item.m8f_tenant_id == tenant_id
        else None
    )
    payload = None
    if task_payload is not None:
        payload = _nest_payload_under_task_variable(
            session,
            tenant_id=tenant_id,
            work_item_id=work_item_id,
            task_payload={k: v for k, v in task_payload.items() if k not in _ENGINE_DATA_KEYS},
        )
        payload = {str(key): _stringify_metadata_value(value) for key, value in payload.items()}
    try:
        _reject_task_write_if_instance_suspended(
            session, tenant_id=tenant_id, work_item_id=work_item_id, action="complete"
        )
        _reject_in_app_completion_of_external_form_task(
            session, tenant_id=tenant_id, work_item_id=work_item_id
        )
        completed_task = api.execute_command(
            session,
            api.CompleteTaskCommand(
                tenant_id=tenant_id,
                work_item_id=work_item_id,
                user_id=user_id,
                task_payload=payload,
            ),
        )
    except ServiceTaskExecutionError as exc:
        # Core records task_completed only after workflow advancement returns.
        # Here the following automatic step raised during advancement, so that
        # event was not recorded. Record it once and commit the completed user
        # task before returning; otherwise request teardown rolls back the
        # command and leaves the task open for duplicate submission.
        if not _task_completion_is_established(
            session,
            work_item=work_item,
            tenant_id=tenant_id,
            process_instance_id=process_instance_id,
        ):
            LOGGER.warning(
                "Not committing service-task failure because user-task completion could not be verified",
                extra={
                    "tenant_id": sanitize_log_value(tenant_id),
                    "process_instance_id": sanitize_log_value(process_instance_id),
                },
            )
            raise
        if work_item.task_guid:
            _record_task_completed_event_if_missing(
                session,
                tenant_id=tenant_id,
                process_instance_id=process_instance_id,
                task_guid=work_item.task_guid,
                user_id=user_id,
            )
        session.commit()
        if process_instance_id is not None:
            record_task_completed(tenant_id, task_type="UserTask")
        raise _automatic_step_failure_api_error(process_instance_id, str(exc)) from exc
    except BpmnCoreError as exc:
        raise _map_execution_error(session, exc) from exc
    except Exception as exc:
        # Spiff wraps script failures in WorkflowTaskException. Core may have
        # already transitioned the process to Error and recorded the failed task.
        # Preserve that state and add the host's diagnostic before committing
        # the user-task completion. The host cannot import
        # SpiffWorkflow internals, so require its exact defining module and
        # complete task context. Unexpected task-context exceptions are logged
        # and propagated without committing the user-task completion.
        task_context = _workflow_task_exception_context(exc)
        if task_context is None:
            if getattr(exc, "task", None) is not None:
                LOGGER.warning(
                    "Propagating unrecognized task-context exception during task completion",
                    extra={
                        "exception_type": f"{type(exc).__module__}.{type(exc).__name__}",
                    },
                )
            raise
        failed_task, failed_task_spec = task_context
        failed_task_guid = str(failed_task.id) if getattr(failed_task, "id", None) else None
        failed_task_name = (
            getattr(failed_task_spec, "bpmn_name", None)
            or getattr(failed_task_spec, "name", None)
            or "Automatic task"
        )
        failure_detail = _sanitize_automatic_step_failure_detail(f"{failed_task_name}: {exc}")
        if not _task_completion_is_established(
            session,
            work_item=work_item,
            tenant_id=tenant_id,
            process_instance_id=process_instance_id,
        ):
            LOGGER.warning(
                "Not committing script-task failure because user-task completion could not be verified",
                extra={
                    "tenant_id": sanitize_log_value(tenant_id),
                    "process_instance_id": sanitize_log_value(process_instance_id),
                },
            )
            raise
        if work_item.task_guid:
            _record_task_completed_event_if_missing(
                session,
                tenant_id=tenant_id,
                process_instance_id=process_instance_id,
                task_guid=work_item.task_guid,
                user_id=user_id,
            )
        status = session.scalar(
            select(ProcessInstanceModel.status).where(
                ProcessInstanceModel.id == process_instance_id,
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
            )
        )
        if status != ProcessInstanceStatus.error.value:
            api.execute_command(
                session,
                api.ErrorProcessInstanceCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    user_id=user_id,
                ),
            )
            if failed_task_guid is not None:
                api.execute_command(
                    session,
                    api.RecordProcessInstanceEventCommand(
                        tenant_id=tenant_id,
                        process_instance_id=process_instance_id,
                        event_type="task_failed",
                        task_guid=failed_task_guid,
                        user_id=user_id,
                    ),
                )
        _record_process_instance_error(
            session,
            tenant_id=tenant_id,
            process_instance_id=process_instance_id,
            task_guid=failed_task_guid,
            message=failure_detail,
        )
        session.commit()
        record_task_completed(tenant_id, task_type="UserTask")
        raise _automatic_step_failure_api_error(process_instance_id, failure_detail) from exc
    process_instance_id = completed_task.process_instance_id
    status = session.scalar(
        select(ProcessInstanceModel.status).where(
            ProcessInstanceModel.id == process_instance_id,
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
        )
    )
    if status is None:
        raise ApiError("not_found", "Process instance not found", 404)
    # Capture the response before notification hooks can commit or expire ORM state.
    result = TaskCompletionResult(process_instance_id=process_instance_id, status=status)
    record_task_completed(tenant_id, task_type="UserTask")
    terminal = _emit_process_instance_terminal_log(
        session, tenant_id=tenant_id, process_instance_id=process_instance_id
    )
    if terminal == "complete":
        record_process_instance_terminal(tenant_id, outcome="completed")
    elif terminal == "cancelled":  # the last human undo task of a cancel
        record_process_instance_terminal(tenant_id, outcome="cancelled")
    _emit_external_form_requests(session, tenant_id=tenant_id, process_instance_id=process_instance_id)
    return result


def _nest_payload_under_task_variable(
    session: Session,
    *,
    tenant_id: str,
    work_item_id: int,
    task_payload: dict[str, Any],
) -> dict[str, Any]:
    """Honor a user task's ``spiffworkflow:variableName``.

    A user task may declare ``<spiffworkflow:variableName>x</...>``, meaning
    "collect this form into ``x``" -- downstream tasks then read
    ``x.get("field")``. SpiffWorkflow parses it onto ``UserTask.variable`` and
    exposes ``add_data_from_form`` to apply it, but nothing in the host, core
    or SpiffWorkflow itself ever calls that method, so the nesting was silently
    dropped: core stores the form flat and re-applies it flat, leaving ``x`` at
    whatever an init script seeded it with. Nest here, at the one choke point
    every completion path already funnels through.

    The reserved ``outcome`` gateway variable stays top-level -- gateway
    conditions read it unqualified.
    """
    task = session.get(WorkItemModel, work_item_id)
    if task is None or task.m8f_tenant_id != tenant_id:
        return dict(task_payload)
    variable = _user_task_form_variable(task)
    if not variable:
        return dict(task_payload)
    nested = {key: value for key, value in task_payload.items() if key != "outcome"}
    # Core applies the payload with a shallow update, so merge onto whatever
    # scripts/earlier steps already put under the variable instead of
    # replacing it wholesale.
    existing = _task_data(session, tenant_id=tenant_id, task_guid=task.task_guid).get(variable)
    base = existing if isinstance(existing, dict) else {}
    payload: dict[str, Any] = {variable: {**base, **nested}}
    if "outcome" in task_payload:
        payload["outcome"] = task_payload["outcome"]
    return payload


def _user_task_form_variable(task: WorkItemModel) -> str | None:
    """Return the task spec's serialized ``variable``, if it declares one.

    ``variable`` is the serializer's name for ``spiffworkflow:variableName``
    (SpiffWorkflow/spiff/serializer/task_spec.py). It reaches us through the
    human task's ``json_metadata["task_definition_properties"]``.
    """
    metadata = task.json_metadata if isinstance(task.json_metadata, dict) else {}
    props = metadata.get("task_definition_properties")
    if not isinstance(props, dict):
        return None
    variable = props.get("variable")
    return variable.strip() if isinstance(variable, str) and variable.strip() else None


_TERMINAL_TASK_STATES = frozenset({"COMPLETED", "ERROR", "CANCELLED"})


def _last_state_change(properties_json: Any) -> float | None:
    """Spiff's own per-task state-change stamp. Use this, not
    ``TaskModel.ended_at``: core rewrites that on every persist."""
    value = properties_json.get("last_state_change") if isinstance(properties_json, dict) else None
    return float(value) if isinstance(value, (int, float)) else None


def _task_data(session: Session, *, tenant_id: str, task_guid: str | None) -> dict[str, Any]:
    """Current task data (``TaskModel.json_data_hash -> JsonDataModel.data``), tenant-scoped."""
    if not task_guid:
        return {}

    from m8flow_core.models.json_data import JsonDataModel
    from m8flow_core.models.task import TaskModel

    task = session.scalars(
        select(TaskModel).where(
            TaskModel.guid == task_guid,
            TaskModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    if task is None or not task.json_data_hash:
        return {}
    json_data = JsonDataModel.get_for_tenant(session, tenant_id, task.json_data_hash)
    if json_data is None or not isinstance(json_data.data, dict):
        return {}
    return json_data.data


# Spiff keeps BPMN data objects in workflow.data["data_objects"]. That is engine
# state, not a process variable: never show it in a form and never accept it from
# one, or it replaces the engine's store.
_ENGINE_DATA_KEYS = frozenset({"data_objects"})


def _process_data(session: Session, *, tenant_id: str, process_instance_id: int) -> dict[str, Any]:
    """Accumulated process variables for the instance, minus core's internal ``__m8f*``
    keys (e.g. the serialized workflow state) and Spiff's ``data_objects`` store. Core
    stores user-task submissions here, not on the task, so a task's own ``_task_data``
    is usually ``{}``."""
    from m8flow_core.models.json_data import JsonDataModel

    instance = session.get(ProcessInstanceModel, process_instance_id)
    if instance is None or instance.m8f_tenant_id != tenant_id:
        return {}
    data_hash = getattr(instance.bpmn_process, "json_data_hash", None)
    if not data_hash:
        return {}
    json_data = JsonDataModel.get_for_tenant(session, tenant_id, data_hash)
    if json_data is None or not isinstance(json_data.data, dict):
        return {}
    return {
        key: value
        for key, value in json_data.data.items()
        if not key.startswith("__m8f") and key not in _ENGINE_DATA_KEYS
    }


_ERROR_MESSAGE_MAX_LENGTH = 4000


def _sanitize_automatic_step_failure_detail(failure_detail: str) -> str:
    from m8flow_backend.services.nats_monitoring_service import redact_bounded

    return redact_bounded(failure_detail, _ERROR_MESSAGE_MAX_LENGTH)


def _automatic_step_failure_api_error(
    process_instance_id: int | None, failure_detail: str
) -> ApiError:
    failure_detail = _sanitize_automatic_step_failure_detail(failure_detail)
    message = f"The task was submitted, but the next automatic step failed: {failure_detail}"
    if process_instance_id is not None:
        message += f" Process instance {process_instance_id} is now in Error."
    return ApiError(
        "automatic_step_failed",
        message[:_ERROR_MESSAGE_MAX_LENGTH],
        500,
        task_submitted=True,
        automatic_step_error_message=failure_detail[:_ERROR_MESSAGE_MAX_LENGTH],
        process_instance_id=process_instance_id,
    )


def _record_process_instance_error(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_guid: str | None,
    message: str,
) -> None:
    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    session.add(
        ProcessInstanceErrorModel(
            m8f_tenant_id=tenant_id,
            process_instance_id=process_instance_id,
            task_guid=task_guid,
            message=message[:_ERROR_MESSAGE_MAX_LENGTH],
            created_at_in_seconds=int(time.time()),
        )
    )


def record_service_task_error(*, context: Any, exc: BaseException) -> None:
    """Persist why a service task failed, on its own committed session: the
    request session that ran the task rolls back on the error response, and
    the scheduler swallows the exception into a batch error. Never raises --
    losing the message must not mask the original failure.

    Only a ``ServiceTaskExecutionError``'s text is meant for users (its
    registry wrappers mask secrets in it); any other exception may carry
    internals such as SQL, so only its type is kept.
    """
    if context is None or getattr(context, "process_instance_id", None) is None:
        return
    try:
        from m8flow_core.errors import ServiceTaskExecutionError

        from m8flow_backend.db import session_scope
        from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

        if isinstance(exc, ServiceTaskExecutionError):
            message = str(exc).strip() or type(exc).__name__
        else:
            message = f"Service task failed ({type(exc).__name__})"
        message = message[:_ERROR_MESSAGE_MAX_LENGTH]
        # Always recorded: the failure happens before core decides whether an
        # error boundary catches it. A caught error's row isn't shown -- the
        # instance doesn't go to Error and core records no task_failed for it.
        with session_scope() as session:
            session.add(
                ProcessInstanceErrorModel(
                    m8f_tenant_id=context.tenant_id,
                    process_instance_id=context.process_instance_id,
                    task_guid=context.task_guid,
                    message=message,
                    created_at_in_seconds=int(time.time()),
                )
            )
    except Exception:
        LOGGER.exception(
            "Failed to record service task error for process instance %s",
            context.process_instance_id,
        )


def list_instance_errors(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> list[tuple[str | None, str]]:
    """``(task_guid, message)`` per recorded automatic-task failure, oldest first
    (``dict(...)`` keeps the latest message per task)."""
    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    return [
        (task_guid, message)
        for task_guid, message in session.execute(
            select(ProcessInstanceErrorModel.task_guid, ProcessInstanceErrorModel.message)
            .where(
                ProcessInstanceErrorModel.m8f_tenant_id == tenant_id,
                ProcessInstanceErrorModel.process_instance_id == process_instance_id,
            )
            .order_by(ProcessInstanceErrorModel.id)
        )
    ]


# Events that begin an execution attempt. A failure belongs to the attempt it
# happened in, whichever side of that attempt's Error event its task_failed
# landed on: core records task_failed first, the host's script paths after.
_ATTEMPT_START_EVENTS = frozenset(
    {"process_instance_created", "process_instance_retried", "process_instance_resumed"}
)


def _failure_messages(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> tuple[dict[int, str | None], str | None]:
    """The recorded failure message for each ``task_failed`` and
    ``process_instance_error`` event, taken from that event's own execution
    attempt, and the message of the latest Error. A caught
    connector error has a row but no ``task_failed`` event, so it never
    becomes an Error's message, and an attempt with no failure message of its
    own never reaches back to an earlier one."""
    import math

    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    events = session.execute(
        select(
            ProcessInstanceEventModel.id,
            ProcessInstanceEventModel.event_type,
            ProcessInstanceEventModel.task_guid,
            ProcessInstanceEventModel.occurred_at,
        )
        .where(
            ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
            ProcessInstanceEventModel.process_instance_id == process_instance_id,
        )
        .order_by(ProcessInstanceEventModel.occurred_at, ProcessInstanceEventModel.id)
    ).all()
    rows = session.execute(
        select(
            ProcessInstanceErrorModel.task_guid,
            ProcessInstanceErrorModel.message,
            ProcessInstanceErrorModel.created_at_in_seconds,
            ProcessInstanceErrorModel.created_at,
        )
        .where(
            ProcessInstanceErrorModel.m8f_tenant_id == tenant_id,
            ProcessInstanceErrorModel.process_instance_id == process_instance_id,
        )
        .order_by(ProcessInstanceErrorModel.id)
    ).all()

    def utc(value: datetime) -> datetime:
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)  # stored as UTC; SQLite drops the zone

    attempts: list[list[Any]] = [[]]
    begins: list[datetime | None] = [None]
    for event in events:
        if event.event_type in _ATTEMPT_START_EVENTS and attempts[-1]:
            attempts.append([])
            begins.append(utc(event.occurred_at) if event.occurred_at else None)
        attempts[-1].append(event)
    begins.append(None)

    def in_attempt_window(row: Any, begin: datetime | None, end: datetime | None) -> bool:
        if row.created_at is not None:
            # Half-open, so a row belongs to exactly one attempt even when a
            # retry starts in the same second as the previous failure.
            at = utc(row.created_at)
            return (begin is None or begin <= at) and (end is None or at < end)
        # Rows from before created_at existed carry whole seconds only.
        # ponytail: such a row in a retry's own second shows on both attempts.
        seconds = row.created_at_in_seconds
        return (begin is None or math.floor(begin.timestamp()) <= seconds) and (
            end is None or seconds <= math.floor(end.timestamp())
        )

    messages: dict[int, str | None] = {}
    latest_error: str | None = None
    seen_error_event = False
    attempt_message: str | None = None
    for index, attempt in enumerate(attempts):
        in_attempt = [row for row in rows if in_attempt_window(row, begins[index], begins[index + 1])]

        def newest(task_guid: str | None) -> str | None:
            return next((row.message for row in reversed(in_attempt) if row.task_guid == task_guid), None)

        failed = [event.task_guid for event in attempt if event.event_type == "task_failed" and event.task_guid]
        attempt_message = (newest(failed[-1]) if failed else None) or newest(None)
        for event in attempt:
            if event.event_type == "task_failed":
                messages[event.id] = newest(event.task_guid) if event.task_guid else None
            elif event.event_type == "process_instance_error":
                messages[event.id] = latest_error = attempt_message
                seen_error_event = True
    # No Error event at all (older data): the latest attempt's failure, never an
    # earlier attempt's.
    return messages, latest_error if seen_error_event else attempt_message


def _unhandled_error_message(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> str | None:
    """Why the instance is in Error: the failure message of the attempt that
    ended in its latest ``process_instance_error`` event."""
    return _failure_messages(session, tenant_id=tenant_id, process_instance_id=process_instance_id)[1]


def _latest_failed_task_retry_message(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> str | None:
    """Return the latest failed manual task-retry message for instance detail."""
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    attempt = session.execute(
        select(TaskRetryAttemptModel.outcome, TaskRetryAttemptModel.failure_message)
        .where(
            TaskRetryAttemptModel.m8f_tenant_id == tenant_id,
            TaskRetryAttemptModel.process_instance_id == process_instance_id,
        )
        .order_by(TaskRetryAttemptModel.id.desc())
        .limit(1)
    ).first()
    if attempt is None or attempt.outcome != "failed" or not attempt.failure_message:
        return None
    return _sanitize_automatic_step_failure_detail(attempt.failure_message)


def suspend_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> ProcessInstanceModel:
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            return api.execute_command(
                session,
                api.SuspendProcessInstanceCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    user_id=user_id,
                ),
            )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def resume_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> ProcessInstanceModel:
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            return api.execute_command(
                session,
                api.ResumeProcessInstanceCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    user_id=user_id,
                ),
            )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def _has_failed_compensation(session: Session, *, tenant_id: str, process_instance_id: int) -> bool:
    """Report a detail-page hint. Core decides retry eligibility during dispatch."""
    query = getattr(api, "GetProcessInstanceCompensationsQuery", None)
    return query is not None and any(
        record.status == "failed"
        for record in api.execute_query(session, query(tenant_id, process_instance_id))
    )


def task_retry_availability(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_run_id: str,
    user_id: int,
) -> api.TaskRetryAvailability:
    """Return core's retry eligibility and attempt history for one task run."""
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            return api.execute_query(
                session,
                api.GetTaskRetryAvailabilityQuery(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    task_run_id=task_run_id,
                    user_id=user_id,
                ),
            )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def task_retry_attempt_details(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_run_id: str,
) -> dict[int, dict[str, str | None]]:
    """Return host-visible audit fields omitted by core's eligibility summary."""
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel
    from m8flow_core.models.user import UserModel

    rows = session.execute(
        select(
            TaskRetryAttemptModel.attempt_number,
            TaskRetryAttemptModel.failure_message,
            UserModel.display_name,
            UserModel.username,
        )
        .outerjoin(UserModel, UserModel.id == TaskRetryAttemptModel.actor_user_id)
        .where(
            TaskRetryAttemptModel.m8f_tenant_id == tenant_id,
            TaskRetryAttemptModel.process_instance_id == process_instance_id,
            TaskRetryAttemptModel.task_run_id == task_run_id,
        )
    ).all()
    return {
        attempt_number: {
            "actor": display_name or username,
            "failure_message": (
                _sanitize_automatic_step_failure_detail(failure_message)
                if failure_message
                else None
            ),
        }
        for attempt_number, failure_message, display_name, username in rows
    }


def _task_retry_error(session: Session, exc: BpmnCoreError) -> ApiError:
    """Keep the task-retry API errors stable and separate from compensation retry."""
    from m8flow_core.errors import (
        NonRetryableTaskError,
        RetryInstanceStateError,
        TaskRetryLimitExceededError,
    )

    if isinstance(exc, RetryInstanceStateError):
        return ApiError("invalid_instance_state", str(exc), 409)
    if isinstance(exc, NonRetryableTaskError):
        return ApiError("non_retryable_activity", str(exc), 409)
    if isinstance(exc, TaskRetryLimitExceededError):
        return ApiError("retry_limit_reached", str(exc), 409)
    return _map_execution_error(session, exc)


def _record_task_retry_failure(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_run_id: str,
    attempt: Any,
) -> None:
    """Persist retry failure details for the Designer error banner and Events tab.

    Core keeps the selected task run's failure message on its retry-attempt
    row. If that task succeeded but a later automatic task failed while core
    advanced the workflow, the attempt is successful and core currently only
    exposes the later task's ``task_failed`` event. Record a task-specific
    fallback in that case so the host never leaves the Error message empty.
    """
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    process_status = session.scalar(
        select(ProcessInstanceModel.status).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.id == process_instance_id,
        )
    )
    if process_status != ProcessInstanceStatus.error.value:
        return

    if attempt.outcome == "failed":
        task_guid = attempt.task_run_id or task_run_id
        message = (
            _sanitize_automatic_step_failure_detail(attempt.failure_message)
            if attempt.failure_message
            else "The retried task failed."
        )
    elif attempt.outcome == "succeeded":
        later_failure = session.execute(
            select(ProcessInstanceEventModel.task_guid)
            .where(
                ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
                ProcessInstanceEventModel.process_instance_id == process_instance_id,
                ProcessInstanceEventModel.event_type == "task_failed",
                ProcessInstanceEventModel.occurred_at >= attempt.started_at,
                ProcessInstanceEventModel.task_guid.is_not(None),
            )
            .order_by(
                ProcessInstanceEventModel.occurred_at.desc(),
                ProcessInstanceEventModel.id.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()
        if later_failure is None:
            return
        task_guid = later_failure
        task = session.execute(
            select(
                TaskDefinitionModel.typename,
                TaskDefinitionModel.bpmn_name,
                TaskDefinitionModel.bpmn_identifier,
            )
            .join(TaskModel, TaskModel.task_definition_id == TaskDefinitionModel.id)
            .where(
                TaskModel.m8f_tenant_id == tenant_id,
                TaskModel.process_instance_id == process_instance_id,
                TaskModel.guid == task_guid,
            )
            .limit(1)
        ).first()
        task_type = task.typename if task and task.typename else "Workflow task"
        task_name = task.bpmn_name if task and task.bpmn_name else None
        task_id = task.bpmn_identifier if task and task.bpmn_identifier else None
        label = (
            f"{task_type} '{task_name}'"
            if task_name
            else f"{task_type} '{task_id}'"
            if task_id
            else task_type
        )
        message = f"{label} failed after the retried task completed."
    else:
        return

    # A service-task callback may already have persisted a more useful message
    # in its own committed session. Keep it and avoid adding a duplicate row.
    already_recorded = session.scalar(
        select(ProcessInstanceErrorModel.id)
        .where(
            ProcessInstanceErrorModel.m8f_tenant_id == tenant_id,
            ProcessInstanceErrorModel.process_instance_id == process_instance_id,
            ProcessInstanceErrorModel.task_guid == task_guid,
            ProcessInstanceErrorModel.created_at >= attempt.started_at,
        )
        .limit(1)
    )
    if already_recorded is not None:
        return
    _record_process_instance_error(
        session,
        tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        task_guid=task_guid,
        message=message,
    )


def retry_failed_task_run(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_run_id: str,
    user_id: int,
) -> ProcessInstanceModel:
    """Retry one failed Service Task or Script Task using core's pinned checkpoint."""
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            instance = api.execute_command(
                session,
                api.RetryFailedTaskCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    task_run_id=task_run_id,
                    user_id=user_id,
                    commit_attempt=True,
                ),
            )
        attempt = session.execute(
            select(TaskRetryAttemptModel)
            .where(
                TaskRetryAttemptModel.m8f_tenant_id == tenant_id,
                TaskRetryAttemptModel.process_instance_id == process_instance_id,
                TaskRetryAttemptModel.task_run_id == task_run_id,
            )
            .order_by(TaskRetryAttemptModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if attempt is not None:
            _record_task_retry_failure(
                session,
                tenant_id=tenant_id,
                process_instance_id=process_instance_id,
                task_run_id=task_run_id,
                attempt=attempt,
            )
        _emit_external_form_requests(
            session, tenant_id=tenant_id, process_instance_id=instance.id
        )
        return instance
    except BpmnCoreError as exc:
        raise _task_retry_error(session, exc) from exc


def _compensation_only_retry_command() -> Callable[..., object] | None:
    command = getattr(api, "RetryProcessInstanceCommand", None)
    if not callable(command):
        return None
    try:
        command_signature = signature(command)
        option = command_signature.parameters.get("compensation_only")
        if option is None or option.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            return None
        command_signature.bind(tenant_id="", process_instance_id=0, user_id=0, compensation_only=True)
    except (TypeError, ValueError):
        return None
    return command


def retry_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> ProcessInstanceModel:
    """Retry failed compensation in a transaction owned by this operation."""
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.authorization import PROCESS_RETRY_COMMAND, require_command_authorization
    from m8flow_core.services.tenant_users import tenant_identifiers_for, user_belongs_to_tenant

    from m8flow_backend.authorization import actor_is_super_admin, instance_initiator_scope

    if session.in_transaction():
        raise RuntimeError("Compensation retry requires a session without an active transaction")

    tenant_token = set_context_tenant_id(tenant_id)
    try:
        instance = session.scalar(
            select(ProcessInstanceModel).where(
                ProcessInstanceModel.id == process_instance_id,
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
            )
        )
        user = session.get(UserModel, user_id)
        if instance is None or user is None:
            raise ApiError("not_found", "Process instance not found", 404)
        if not actor_is_super_admin(user) and not user_belongs_to_tenant(
            user, tenant_identifiers_for(session, tenant_id)
        ):
            raise ApiError("not_found", "Process instance not found", 404)
        if instance_initiator_scope(user, session=session) not in (None, instance.process_initiator_id):
            raise ApiError("not_found", "Process instance not found", 404)

        require_command_authorization(
            session,
            tenant_id=tenant_id,
            actor_user_id=user_id,
            command_key=PROCESS_RETRY_COMMAND,
            resource_id=process_instance_id,
        )
        retry_command = _compensation_only_retry_command()
        if retry_command is None:
            raise ApiError("invalid_state", "The installed core does not support compensation-only retry", 409)

        # End the authorization read transaction before core opens its own baseline session.
        session.commit()
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            try:
                instance = api.execute_command(
                    session,
                    retry_command(
                        tenant_id=tenant_id,
                        process_instance_id=process_instance_id,
                        user_id=user_id,
                        compensation_only=True,
                    ),
                )
                session.commit()
            except BpmnCoreError as exc:
                raise _map_execution_error(session, exc) from exc
            finally:
                # Clear partial writes before membership restoration commits.
                session.rollback()
        _emit_external_form_requests(session, tenant_id=tenant_id, process_instance_id=instance.id)
        if _emit_process_instance_terminal_log(
            session, tenant_id=tenant_id, process_instance_id=instance.id
        ) == "cancelled":  # retried undo finished a cancel
            record_process_instance_terminal(tenant_id, outcome="cancelled")
        session.commit()
        return instance
    except BpmnCoreError as exc:
        session.rollback()
        raise map_bpmn_error(exc) from exc
    except Exception:
        session.rollback()
        raise
    finally:
        reset_context_tenant_id(tenant_token)


def terminate_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> ProcessInstanceModel:
    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            instance = api.execute_command(
                session,
                api.TerminateProcessInstanceCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    user_id=user_id,
                ),
            )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc
    record_process_instance_terminal(tenant_id, outcome="terminated")
    _emit_process_instance_terminal_log(
        session, tenant_id=tenant_id, process_instance_id=instance.id
    )
    _cancel_external_form_requests(session, tenant_id=tenant_id, process_instance_id=instance.id)
    return instance


def cancel_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
    reason: str | None = None,
) -> ProcessInstanceModel:
    """Cancel an instance: core undoes its completed work, then ends it ``cancelled``.

    The reason is stored host-side (core has no column for it), only when this
    call actually starts the cancel; repeating a cancel changes nothing. Core
    holds the instance's row lock until commit, so of two cancels at the same
    moment the later one finds the first one's row and adds none. If an
    undo step fails, core flushes the recovery point and ``_map_execution_error``
    commits it with the reason, so "Retry compensation" can finish the cancel.
    """
    from m8flow_backend.models.process_instance_cancellation import (
        CANCEL_REASON_MAX_LENGTH,
        ProcessInstanceCancellationModel,
    )

    reason = (reason or "").strip() or None
    if reason is not None and len(reason) > CANCEL_REASON_MAX_LENGTH:
        raise ApiError(
            "invalid_cancel_reason",
            f"Cancel reason must be at most {CANCEL_REASON_MAX_LENGTH} characters",
            400,
        )

    def store_reason() -> bool:
        if _was_cancelled(session, tenant_id=tenant_id, process_instance_id=process_instance_id):
            return False
        session.add(
            ProcessInstanceCancellationModel(
                m8f_tenant_id=tenant_id,
                process_instance_id=process_instance_id,
                user_id=user_id,
                reason=reason,
            )
        )
        session.flush()
        return True

    try:
        with _acting_tenant_membership(session, tenant_id=tenant_id, user_id=user_id):
            instance = api.execute_command(
                session,
                api.CancelProcessInstanceCommand(
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    user_id=user_id,
                ),
            )
    except BpmnCoreError as exc:
        if getattr(exc, "compensation_recovery_flushed", False):
            store_reason()
            _cancel_external_form_requests(session, tenant_id=tenant_id, process_instance_id=process_instance_id)
        raise _map_execution_error(session, exc) from exc
    if not store_reason():
        return instance  # a repeated cancel: keep the undo tasks' links, report nothing twice
    # Retire the stopped flow's links first, then issue links for human undo tasks.
    _cancel_external_form_requests(session, tenant_id=tenant_id, process_instance_id=instance.id)
    _emit_external_form_requests(session, tenant_id=tenant_id, process_instance_id=instance.id)
    if _emit_process_instance_terminal_log(session, tenant_id=tenant_id, process_instance_id=instance.id) == "cancelled":
        record_process_instance_terminal(tenant_id, outcome="cancelled")
    return instance


def _was_cancelled(session: Session, *, tenant_id: str, process_instance_id: int) -> bool:
    """Whether a cancel started: ``cancel_instance`` stores one row, even without a reason."""
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    return (
        session.scalar(
            select(ProcessInstanceCancellationModel.id)
            .where(
                ProcessInstanceCancellationModel.m8f_tenant_id == tenant_id,
                ProcessInstanceCancellationModel.process_instance_id == process_instance_id,
            )
            .limit(1)
        )
        is not None
    )


def _has_failed_cancel() -> Any:
    """SQL condition: in error because an undo step of its cancel failed.

    Once a cancel starts, only a failed undo step can put the instance in error.
    """
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    return and_(
        ProcessInstanceModel.status == ProcessInstanceStatus.error.value,
        exists().where(
            ProcessInstanceCancellationModel.m8f_tenant_id == ProcessInstanceModel.m8f_tenant_id,
            ProcessInstanceCancellationModel.process_instance_id == ProcessInstanceModel.id,
        ),
    )


def latest_cancel_reason(session: Session, *, tenant_id: str, process_instance_id: int) -> str | None:
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    return session.scalar(
        select(ProcessInstanceCancellationModel.reason)
        .where(
            ProcessInstanceCancellationModel.m8f_tenant_id == tenant_id,
            ProcessInstanceCancellationModel.process_instance_id == process_instance_id,
        )
        .order_by(ProcessInstanceCancellationModel.id.desc())
        .limit(1)
    )


def _delete_compensation_journal(session: Session, *, tenant_id: str, process_instance_id: int) -> None:
    # The migration can create or adopt these tables even if core does not map them.
    inspector = sa_inspect(session.connection())
    foreign_keys = inspector.get_multi_foreign_keys(
        filter_names=("compensation_scope", "compensation_run", "compensation_record"),
    )
    journal_names = {name for _, name in foreign_keys}
    delete_order = TopologicalSorter[str]()
    for (_, name), constraints in foreign_keys.items():
        delete_order.add(name)
        for constraint in constraints:
            parent = constraint["referred_table"]
            if (
                parent != name
                and parent in journal_names
                and constraint.get("referred_schema") in (None, inspector.default_schema_name)
            ):
                delete_order.add(parent, name)

    try:
        ordered_names = tuple(delete_order.static_order())
    except CycleError as exc:
        raise RuntimeError("Cannot delete process instance with cyclic compensation journal foreign keys") from exc

    for name in ordered_names:
        journal = table(name, column("m8f_tenant_id"), column("process_instance_id"))
        session.execute(
            journal.delete().where(
                journal.c.m8f_tenant_id == tenant_id,
                journal.c.process_instance_id == process_instance_id,
            )
        )


def delete_instance(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
) -> int:
    """Permanently delete one *finished* process instance and its run data.

    Only complete / terminated / cancelled / error instances can be deleted; an
    active, suspended or cancelling one must be terminated first (409 otherwise), so deletion never
    races a running workflow. Core has no delete command, so this removes the
    instance through the ORM: the ProcessInstanceModel relationships cascade
    to tasks, human tasks (and their potential owners), events, metadata and
    scheduler jobs. The compensation journal and host-side rows keyed only by
    ``process_instance_id`` are removed explicitly. Shared rows such as the
    process definition, its ``bpmn_process``, and content-addressed JSON data are kept.
    """
    from sqlalchemy import delete as sql_delete

    from m8flow_backend.models.external_form_request import ExternalFormRequestModel
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel
    from m8flow_backend.models.native import (
        ProcessInstanceFileDataModel,
        TaskDraftDataModel,
        TaskInstructionsForEndUserModel,
    )

    instance = session.get(ProcessInstanceModel, process_instance_id)
    if instance is None or instance.m8f_tenant_id != tenant_id:
        raise ApiError("not_found", "Process instance not found", 404)
    if _instance_status_value(instance.status) not in _TERMINAL_INSTANCE_STATUSES:
        raise ApiError(
            "process_instance_not_finished",
            f"Process instance is {_instance_status_value(instance.status)}; "
            "only complete, terminated, cancelled or error instances can be deleted. "
            "Terminate it first.",
            409,
        )
    _delete_compensation_journal(session, tenant_id=tenant_id, process_instance_id=process_instance_id)
    for model in (
        TaskDraftDataModel,
        TaskInstructionsForEndUserModel,
        ProcessInstanceFileDataModel,
        ExternalFormRequestModel,
        ProcessInstanceCancellationModel,
        ProcessInstanceCalledReleases,
    ):
        session.execute(
            sql_delete(model).where(
                model.process_instance_id == process_instance_id,
                model.m8f_tenant_id == tenant_id,
            )
        )
    session.delete(instance)
    session.flush()
    LOGGER.info(
        "process_instance.deleted tenant_id=%s process_instance_id=%s",
        sanitize_log_value(tenant_id),
        process_instance_id,
    )
    return process_instance_id


def called_release_file(
    session: Session, *, tenant_id: str, instance_id: int, process_id: str,
) -> tuple[ProcessModelRelease, str] | None:
    from m8flow_backend.catalog import versions

    recorded = session.get(ProcessInstanceCalledReleases, (tenant_id, instance_id))
    if recorded is None:
        return None

    unavailable = ApiError("called_release_unavailable", "The recorded called process release is unavailable.", 409)
    if not isinstance(recorded.releases, dict):
        raise unavailable
    if process_id not in recorded.releases:
        return None

    selected = recorded.releases.get(process_id)
    if not isinstance(selected, dict):
        raise unavailable
    model_id = selected.get("model_id")
    reference = selected.get("reference")
    file_name = selected.get("file_name")
    if not all(isinstance(value, str) and value for value in (model_id, reference, file_name)):
        raise unavailable
    entry = versions.release_by_reference(session, tenant_id, model_id, reference)
    if entry is None or file_name not in versions.bpmn_names(entry.contents):
        raise unavailable
    return entry, file_name


def recover_message_subscriptions(
    session: Session,
    *,
    tenant_id: str,
    legacy_resolver: api.CallActivityResolver | None = None,
) -> int:
    """Reindex waits under tenant RLS using the child release pinned to each instance."""
    from m8flow_backend.catalog import versioned
    from m8flow_core.message_upgrade import reindex_message_subscriptions

    def resolve_original(context: api.CallActivityContext):
        pinned = None
        if context.parent_process_instance_id is not None:
            try:
                pinned = called_release_file(
                    session,
                    tenant_id=context.tenant_id,
                    instance_id=context.parent_process_instance_id,
                    process_id=context.called_element,
                )
            except ApiError as exc:
                if exc.error_code != "called_release_unavailable":
                    raise
        if pinned is None:
            return legacy_resolver(context) if legacy_resolver is not None else None
        entry, file_name = pinned
        return api.CallActivityDefinition(
            context.called_element, versioned.bpmn_xml(entry.contents, file_name)
        )

    return reindex_message_subscriptions(session, tenant_id, call_activity_resolver=resolve_original)


def list_instances(
    session: Session,
    *,
    tenant_id: str,
    status: str | None = None,
) -> list[ProcessInstanceModel]:
    try:
        return api.execute_query(
            session,
            api.ListProcessInstancesQuery(tenant_id=tenant_id, status=status),
        )
    except BpmnCoreError as exc:
        raise map_bpmn_error(exc) from exc


def list_pending_tasks(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
) -> list[WorkItemModel]:
    """Return the incomplete work items assigned to the user."""
    assignment = exists(
        select(1).where(
            WorkItemUserModel.work_item_id == WorkItemModel.id,
            WorkItemUserModel.user_id == user_id,
            WorkItemUserModel.m8f_tenant_id == tenant_id,
        )
    )
    stmt = (
        select(WorkItemModel)
        .join(ProcessInstanceModel, ProcessInstanceModel.id == WorkItemModel.process_instance_id)
        .where(
            WorkItemModel.m8f_tenant_id == tenant_id,
            WorkItemModel.completed.is_(False),
            assignment,
            ProcessInstanceModel.status != ProcessInstanceStatus.suspended.value,
        )
        .order_by(WorkItemModel.id)
    )
    return list(session.scalars(stmt))


def _pending_tasks_for_super_admin():
    if not is_super_admin_request():
        raise ApiError("permission_denied", "Super-admin access required", 403)
    return (
        select(WorkItemModel)
        .join(ProcessInstanceModel, ProcessInstanceModel.id == WorkItemModel.process_instance_id)
        .where(
            WorkItemModel.completed.is_(False),
            ProcessInstanceModel.status != ProcessInstanceStatus.suspended.value,
        )
    )


def list_pending_tasks_for_super_admin(session: Session) -> list[WorkItemModel]:
    return list(session.scalars(_pending_tasks_for_super_admin()))


def page_pending_tasks_for_super_admin(
    session: Session, *, tenant_id: str | None, limit: int, offset: int, sort: str,
    assignment: str, user_id: int,
) -> tuple[list[WorkItemModel], int]:
    stmt = _pending_tasks_for_super_admin()
    if tenant_id is not None:
        stmt = stmt.where(WorkItemModel.m8f_tenant_id == tenant_id)
    if assignment == "unassigned":
        stmt = stmt.where(WorkItemModel.actual_owner_id.is_(None))
    elif assignment == "mine":
        stmt = stmt.where(WorkItemModel.actual_owner_id == user_id)
    total = session.scalar(stmt.with_only_columns(func.count(), maintain_column_froms=True))
    order = (
        (WorkItemModel.created_at.asc().nulls_first(), WorkItemModel.id.asc())
        if sort == "oldest"
        else (WorkItemModel.created_at.desc().nulls_last(), WorkItemModel.id.desc())
    )
    return list(session.scalars(stmt.order_by(*order).offset(offset).limit(limit))), int(total or 0)


def list_instances_for_super_admin(
    session: Session, *, status: str | None = None
) -> list[ProcessInstanceModel]:
    if not is_super_admin_request():
        raise ApiError("permission_denied", "Super-admin access required", 403)
    stmt = select(ProcessInstanceModel)
    if status is not None:
        stmt = stmt.where(ProcessInstanceModel.status == status)
    return list(session.scalars(stmt))


INSTANCE_SCOPES = ("mine", "started", "assigned")


def _started_by(user_id: int) -> Any:
    return ProcessInstanceModel.process_initiator_id == user_id


def _assigned_to(user_id: int) -> Any:
    # work_item_user holds direct, lane and group assignees, and outlives completion.
    return exists(
        select(1)
        .select_from(WorkItemModel)
        .join(WorkItemUserModel, WorkItemUserModel.work_item_id == WorkItemModel.id)
        .where(
            WorkItemModel.process_instance_id == ProcessInstanceModel.id,
            WorkItemUserModel.user_id == user_id,
        )
    )


def instance_scope_clause(user_id: int, scope: str | None = None) -> Any:
    """Instances a user started, has a task assigned in, or both.

    ``scope`` "started"/"assigned" narrows to one side; anything else is "mine" (both).
    """
    if scope == "started":
        return _started_by(user_id)
    if scope == "assigned":
        return _assigned_to(user_id)
    return or_(_started_by(user_id), _assigned_to(user_id))


def instance_relation(session: Session, *, process_instance_id: int, user_id: int) -> dict[str, bool]:
    """Whether ``user_id`` started this instance and/or has a task assigned in it."""
    row = session.execute(
        select(_started_by(user_id), _assigned_to(user_id)).where(
            ProcessInstanceModel.id == process_instance_id
        )
    ).first()
    return {"started_by_me": bool(row and row[0]), "assigned_to_me": bool(row and row[1])}


def _scope_instances(stmt: Any, *, viewer_id: int | None, scope: str | None = None) -> Any:
    """Narrow to ``viewer_id``'s instances; ``viewer_id`` None means no narrowing."""
    return stmt if viewer_id is None else stmt.where(instance_scope_clause(viewer_id, scope))


def count_active_process_instances(
    session: Session, *, tenant_id: str | None = None, viewer_id: int | None = None
) -> int:
    """Home-stats support. m8flow_core ships no count/aggregate query
    (every query returns full ORM rows) -- this mirrors
    list_instances_for_super_admin's precedent of a direct, raw ORM query
    that drops the tenant filter entirely when tenant_id is None (meaning
    "all tenants", caller-verified super-admin-only), but reduces
    server-side with COUNT(*) instead of materializing full rows.
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # unlike list_instances_for_super_admin's own is_super_admin_request()
    # guard, deliberately not re-checked here (this is home-stats support,
    # called only from home_controller.get_home_stats after it has already
    # computed super_admin via authorization.actor_is_super_admin(user)).
    stmt = select(func.count()).select_from(ProcessInstanceModel).where(
        ProcessInstanceModel.status.in_(ProcessInstanceModel.active_statuses())
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return int(session.scalar(_scope_instances(stmt, viewer_id=viewer_id)) or 0)


def count_error_process_instances(
    session: Session, *, tenant_id: str | None = None, viewer_id: int | None = None
) -> int:
    """Home-stats support -- see count_active_process_instances for the
    "no native aggregate query in core" rationale. Deliberately a raw COUNT
    rather than wrapping ListErrorProcessInstancesQuery + len(): that query
    only ever applies the same trivial status == "error" filter
    (services/process_instances.py), so counting it directly server-side
    avoids fetching full rows just to discard them.
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # see count_active_process_instances for why this isn't re-checked here.
    stmt = select(func.count()).select_from(ProcessInstanceModel).where(
        ProcessInstanceModel.status == ProcessInstanceStatus.error
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return int(session.scalar(_scope_instances(stmt, viewer_id=viewer_id)) or 0)


def _completed_today_clause(now: datetime | None = None) -> Any:
    """Completed since the server's UTC midnight. Shared by the Home "Completed today"
    card and the instance list's ``completed=today`` filter so the two never disagree."""
    reference = now or datetime.now(timezone.utc)
    start_of_day = reference.replace(hour=0, minute=0, second=0, microsecond=0)
    return and_(
        ProcessInstanceModel.status == ProcessInstanceStatus.complete,
        ProcessInstanceModel.ended_at.is_not(None),
        ProcessInstanceModel.ended_at >= start_of_day,
    )


def count_process_instances_completed_today(
    session: Session,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
    viewer_id: int | None = None,
) -> int:
    """Home-stats support. "Today" is the server's UTC calendar day --
    m8flow_core has no timezone infrastructure anywhere (every
    timestamp is a raw epoch-second integer column), so a per-tenant/user
    local-day boundary is not implemented. Revisit if a tenant needs its
    own local "today" instead of UTC.
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # see count_active_process_instances for why this isn't re-checked here.
    stmt = select(func.count()).select_from(ProcessInstanceModel).where(_completed_today_clause(now))
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return int(session.scalar(_scope_instances(stmt, viewer_id=viewer_id)) or 0)


def average_completion_minutes(
    session: Session, *, tenant_id: str | None = None, viewer_id: int | None = None
) -> float | None:
    """Home-stats support. Average over ALL completed instances (not scoped
    to "today" -- that's count_process_instances_completed_today), using
    started_at -> ended_at. started_at is populated once
    the instance actually starts running (m8flow_core's
    workflow_runtime.py), not at creation. Returns None (not 0) when there
    are no completed instances yet, so the caller can distinguish "no data"
    from "instantly complete".
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # see count_active_process_instances for why this isn't re-checked here.
    stmt = select(ProcessInstanceModel.started_at, ProcessInstanceModel.ended_at).where(
        ProcessInstanceModel.status == ProcessInstanceStatus.complete,
        ProcessInstanceModel.started_at.is_not(None),
        ProcessInstanceModel.ended_at.is_not(None),
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    durations = []
    for started_at, ended_at in session.execute(_scope_instances(stmt, viewer_id=viewer_id)):
        if started_at is not None and ended_at is not None:
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            if ended_at.tzinfo is None:
                ended_at = ended_at.replace(tzinfo=timezone.utc)
            durations.append(max(0.0, (ended_at - started_at).total_seconds()))
    if not durations:
        return None
    return round(sum(durations) / len(durations) / 60, 1)


def list_recent_process_instances(
    session: Session,
    *,
    tenant_id: str | None = None,
    limit: int = 10,
    viewer_id: int | None = None,
) -> list[ProcessInstanceModel]:
    """Home "Recent process instances" support. Newest first by id (monotonic
    creation order). tenant_id=None means all tenants -- caller-verified
    super-admin-only, same convention as the Home-stats count helpers.
    Deliberately a raw ORM select rather than ListProcessInstancesQuery:
    that query always requires a tenant_id and has no limit/order params.
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # see count_active_process_instances for why this isn't re-checked here.
    capped = max(1, min(int(limit), 50))
    stmt = select(ProcessInstanceModel).order_by(ProcessInstanceModel.id.desc()).limit(capped)
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return list(session.scalars(_scope_instances(stmt, viewer_id=viewer_id)))


def process_model_run_stats(
    session: Session, *, tenant_id: str | None
) -> dict[tuple[str, str], dict[str, int | None]]:
    """Per-process-model last_run_at + runs_30d for the Processes list.

    Keyed by ``(tenant_id, process_model_identifier)``, never by the bare
    identifier: model identifiers are catalog paths and DO collide across
    tenants, so grouping on the identifier alone would silently merge two
    tenants' stats into one row on an all-tenants read.

    ``tenant_id`` None means "all tenants" (caller-verified super-admin only).
    runs_30d counts instances whose started_at falls in the last 30 days
    (null starts excluded); last_run_at is max(started_at).
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    runs_30d_expr = func.coalesce(
        func.sum(
            case(
                (
                    (ProcessInstanceModel.started_at.is_not(None))
                    & (ProcessInstanceModel.started_at >= cutoff),
                    1,
                ),
                else_=0,
            )
        ),
        0,
    )
    stmt = select(
        ProcessInstanceModel.m8f_tenant_id,
        ProcessInstanceModel.process_model_identifier,
        func.max(ProcessInstanceModel.started_at),
        runs_30d_expr,
    ).group_by(
        ProcessInstanceModel.m8f_tenant_id,
        ProcessInstanceModel.process_model_identifier,
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    out: dict[tuple[str, str], dict[str, int | None]] = {}
    for row_tenant_id, model_id, last_run, runs_30d in session.execute(stmt):
        out[(str(row_tenant_id), str(model_id))] = {
            "last_run_at": _iso_datetime(last_run),
            "runs_30d": int(runs_30d or 0),
        }
    return out


def process_model_detail_stats(
    session: Session, *, tenant_id: str, process_model_identifier: str
) -> dict[str, int | None]:
    """Key numbers for one process model: last_run, running_now, runs_30d."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    active = ProcessInstanceModel.active_statuses()
    last_run = session.scalar(
        select(func.max(ProcessInstanceModel.started_at)).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == process_model_identifier,
        )
    )
    running_now = session.scalar(
        select(func.count())
        .select_from(ProcessInstanceModel)
        .where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == process_model_identifier,
            ProcessInstanceModel.status.in_(active),
        )
    )
    runs_30d = session.scalar(
        select(func.count())
        .select_from(ProcessInstanceModel)
        .where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == process_model_identifier,
            ProcessInstanceModel.started_at.is_not(None),
            ProcessInstanceModel.started_at >= cutoff,
        )
    )
    return {
        "last_run_at": _iso_datetime(last_run),
        "running_now": int(running_now or 0),
        "runs_30d": int(runs_30d or 0),
    }


def list_process_model_timer_start_schedules(
    session: Session, *, tenant_id: str, process_model_identifier: str
) -> list[dict[str, str | None]]:
    """Return the next due time for each active timer-start schedule.

    Timer-start schedule rows are core-owned recurring scheduler jobs. Filter
    both sides of the join by tenant: a matching process-model identifier in a
    different tenant must never disclose its schedule metadata.
    """
    stmt = (
        select(SchedulerJobModel.run_at)
        .join(
            BpmnProcessDefinitionModel,
            (BpmnProcessDefinitionModel.id == SchedulerJobModel.bpmn_process_definition_id)
            & (BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id),
        )
        .where(
            SchedulerJobModel.m8f_tenant_id == tenant_id,
            SchedulerJobModel.job_type == SchedulerJobType.timer_start.value,
            BpmnProcessDefinitionModel.properties_json[
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
            ].as_string()
            == process_model_identifier,
        )
        .order_by(SchedulerJobModel.run_at, SchedulerJobModel.id)
    )
    return [
        {"next_run_at": _iso_datetime(run_at)}
        for run_at in session.scalars(stmt).all()
    ]


def count_instances_for_process_model(
    session: Session, *, tenant_id: str, process_model_identifier: str
) -> int:
    """How many process instances (any status) exist for this model in the
    tenant. Guards process-model deletion: the designer blocks deleting a
    model that still has instances rather than orphaning their history/audit
    rows (which reference the model by identifier, not FK)."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(ProcessInstanceModel)
            .where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
                ProcessInstanceModel.process_model_identifier == process_model_identifier,
            )
        )
        or 0
    )


def count_instances_for_process_group(
    session: Session, *, tenant_id: str, group_id: str
) -> int:
    """How many process instances exist for models in this group (this id or
    nested under `group_id/`). Guards process-group deletion so run history
    is never orphaned when the group's models are removed from disk."""
    prefix = group_id.rstrip("/") + "/"
    return int(
        session.scalar(
            select(func.count())
            .select_from(ProcessInstanceModel)
            .where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
                or_(
                    ProcessInstanceModel.process_model_identifier == group_id,
                    ProcessInstanceModel.process_model_identifier.startswith(prefix),
                ),
            )
        )
        or 0
    )


def list_recent_instances_for_process_model(
    session: Session,
    *,
    tenant_id: str,
    process_model_identifier: str,
    limit: int = 10,
    viewer_id: int | None = None,
) -> list[dict[str, Any]]:
    """Recent instances for one model. Newest first. Includes starter username."""
    from m8flow_core.models.user import UserModel

    capped = max(1, min(int(limit), 50))
    stmt = (
        select(ProcessInstanceModel, UserModel.username)
        .outerjoin(UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id)
        .where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == process_model_identifier,
        )
        .order_by(ProcessInstanceModel.id.desc())
        .limit(capped)
    )
    stmt = _scope_instances(stmt, viewer_id=viewer_id)
    rows: list[dict[str, Any]] = []
    for instance, username in session.execute(stmt):
        duration: int | None = None
        if instance.started_at is not None and instance.ended_at is not None:
            duration = int((instance.ended_at - instance.started_at).total_seconds())
        rows.append(
            {
                "id": instance.id,
                "started_by": _started_by_display_name(username),
                "started_at": _iso_datetime(instance.started_at),
                "duration_seconds": duration,
                "status": instance.status,
            }
        )
    return rows


TIMER_SYSTEM_DISPLAY_NAME = "M8flow scheduler"


def _started_by_display_name(username: str | None) -> str:
    """Return a human-readable initiator label while preserving identity keys elsewhere."""
    if not username:
        return ""
    from m8flow_backend.identity import TIMER_SYSTEM_USERNAME

    return TIMER_SYSTEM_DISPLAY_NAME if username == TIMER_SYSTEM_USERNAME else username


# Pseudo-status for the list filter: the same live statuses the Home "Active" card counts.
INSTANCE_STATUS_ACTIVE = "active"


def list_instances_for_designer(
    session: Session,
    *,
    tenant_id: str | None,
    status: str | None = None,
    search: str | None = None,
    started_by: str | None = None,
    sort: str | None = None,
    page: int = 1,
    per_page: int = 25,
    viewer_id: int | None = None,
    scope: str | None = None,
    user_id: int | None = None,
    completed_today: bool = False,
    has_failed_cancel: bool | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Process Instances page (m8flow-designer). Real filters/pagination —
    NOT a wrapper around `list_instances`/`ListProcessInstancesQuery`
    (m8flow_core's own query, `api.execute_query`), which take only
    tenant_id/status and return every matching row unpaginated. Raw ORM
    select instead, same "core has no matching query shape, drop to a
    direct SELECT" precedent as `process_model_run_stats`/
    `list_recent_instances_for_process_model` above.

    ``status="active"`` matches every live status (see ``INSTANCE_STATUS_ACTIVE``);
    ``completed_today`` keeps instances completed since UTC midnight. Both mirror
    the Home stat cards that link here.

    `search` matches process_model_display_name/process_model_identifier
    (case-insensitive substring) — no free-text task/summary search, same
    scope as the Templates gallery's own `search` param.

    `started_by` filters by the initiator username. The display label
    "M8flow scheduler" is also accepted as an alias for the timer system
    username. Options for the
    UI dropdown come from `list_instance_owners_for_designer`. `sort` is
    an allowlisted key (see `_INSTANCE_SORTS`) — never a raw column name —
    defaulting to newest-first when unset/unknown.

    ``viewer_id`` narrows to that user's instances (``scope``); ``user_id``
    adds the caller's ``started_by_me``/``assigned_to_me`` to each row.
    """
    from m8flow_core.models.user import UserModel

    capped_per_page = max(1, min(int(per_page), 100))
    capped_page = max(1, int(page))

    def _apply_filters(stmt: Any) -> Any:
        # UserModel is outer-joined on every statement (count included) so the
        # started_by username filter is applied consistently to both the total
        # and the page.
        stmt = stmt.outerjoin(
            UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id
        )
        # tenant_id None == "all tenants": caller-verified super-admin only
        # (auth.resolve_read_tenant_id). Same posture as
        # count_active_process_instances above.
        if tenant_id is not None:
            stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
        if status == INSTANCE_STATUS_ACTIVE:
            stmt = stmt.where(ProcessInstanceModel.status.in_(ProcessInstanceModel.active_statuses()))
        elif status:
            stmt = stmt.where(ProcessInstanceModel.status == status)
        if completed_today:
            stmt = stmt.where(_completed_today_clause())
        if has_failed_cancel is not None:
            stmt = stmt.where(_has_failed_cancel() if has_failed_cancel else not_(_has_failed_cancel()))
        if started_by:
            from m8flow_backend.identity import TIMER_SYSTEM_USERNAME

            filter_username = (
                TIMER_SYSTEM_USERNAME
                if started_by == TIMER_SYSTEM_DISPLAY_NAME
                else started_by
            )
            stmt = stmt.where(UserModel.username == filter_username)
        stmt = _scope_instances(stmt, viewer_id=viewer_id, scope=scope)
        if search:
            like = f"%{search}%"
            stmt = stmt.where(
                or_(
                    ProcessInstanceModel.process_model_display_name.ilike(like),
                    ProcessInstanceModel.process_model_identifier.ilike(like),
                )
            )
        return stmt

    count_stmt = _apply_filters(select(func.count()).select_from(ProcessInstanceModel))
    total = int(session.scalar(count_stmt) or 0)
    pages = (total + capped_per_page - 1) // capped_per_page if capped_per_page else 0

    relation = (
        (_started_by(user_id), _assigned_to(user_id)) if user_id is not None else (sa_false(), sa_false())
    )
    stmt = _apply_filters(select(ProcessInstanceModel, UserModel.username, *relation, _has_failed_cancel()))
    order_by = _INSTANCE_SORTS.get(sort or "", _INSTANCE_SORTS["newest"])()
    stmt = stmt.order_by(*order_by).limit(capped_per_page).offset(
        (capped_page - 1) * capped_per_page
    )

    rows: list[dict[str, Any]] = []
    display_names: dict[tuple[str, str], str] = {}
    for instance, username, started_by_me, assigned_to_me, failed_cancel in session.execute(stmt):
        rows.append(
            {
                "id": instance.id,
                "tenant_id": instance.m8f_tenant_id,
                "process_model_identifier": instance.process_model_identifier,
                "process_model_display_name": _display_name_for_row(instance, display_names),
                "status": instance.status,
                "has_failed_cancel": bool(failed_cancel),
                "started_by": _started_by_display_name(username),
                "started_at": _iso_datetime(instance.started_at),
                "ended_at": _iso_datetime(instance.ended_at),
                "started_by_me": bool(started_by_me),
                "assigned_to_me": bool(assigned_to_me),
            }
        )
    return rows, {"count": len(rows), "total": total, "pages": int(pages)}


# Allowlisted sort keys for list_instances_for_designer -> ORDER BY clauses.
# Deliberately not raw column names off the query string: only these keys are
# honored, anything else falls back to "newest". Each value is a zero-arg
# lambda returning a tuple of ORDER BY expressions (id as a stable tiebreaker
# so equal timestamps/statuses paginate deterministically).
_INSTANCE_SORTS: dict[str, Any] = {
    "newest": lambda: (ProcessInstanceModel.id.desc(),),
    "oldest": lambda: (ProcessInstanceModel.id.asc(),),
    "recent_start": lambda: (
        ProcessInstanceModel.started_at.desc().nullslast(),
        ProcessInstanceModel.id.desc(),
    ),
    "status": lambda: (
        ProcessInstanceModel.status.asc(),
        ProcessInstanceModel.id.desc(),
    ),
}


def list_instance_owners_for_designer(
    session: Session, *, tenant_id: str | None
) -> list[str]:
    """Distinct process-initiator usernames for the tenant's process
    instances — feeds the Process Instances page's "started by" filter
    dropdown. Same tenant-scoped, direct-ORM posture as
    `list_instances_for_designer`; usernames only (the filter matches on
    `UserModel.username`), sorted case-insensitively, NULL initiators
    dropped.
    """
    from m8flow_core.models.user import UserModel

    stmt = (
        select(UserModel.username)
        .join(
            ProcessInstanceModel,
            ProcessInstanceModel.process_initiator_id == UserModel.id,
        )
        .where(UserModel.username.isnot(None))
        .distinct()
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    # Sort in Python: Postgres rejects DISTINCT + ORDER BY lower(username)
    # unless lower(username) is also in the select list. SQLite allowed it,
    # so unit tests didn't catch the 500 on GET .../process-instances/owners.
    return sorted(
        (username for (username,) in session.execute(stmt) if username),
        key=str.lower,
    )


def list_instance_owner_options_for_designer(
    session: Session, *, tenant_id: str | None
) -> list[dict[str, int | str]]:
    """Return stable local user ids and display usernames for owner filters.

    Usernames are display values only: they are not unique across identity
    sources. The local ``UserModel.id`` is the stable key used by the process
    model owner filter, and process-instance rows are still constrained by
    ``tenant_id`` when a concrete tenant is selected.
    """
    from m8flow_core.models.user import UserModel

    stmt = (
        select(UserModel.id, UserModel.username)
        .join(
            ProcessInstanceModel,
            ProcessInstanceModel.process_initiator_id == UserModel.id,
        )
        .where(UserModel.username.isnot(None))
        .distinct()
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return [
        {"id": int(user_id), "username": username}
        for user_id, username in sorted(
            session.execute(stmt),
            key=lambda row: (str(row[1]).casefold(), int(row[0])),
        )
        if username
    ]


def list_process_model_keys_for_instance_owner(
    session: Session, *, tenant_id: str | None, owner_id: int
) -> set[tuple[str, str]]:
    """Return model keys started by the stable local user ``owner_id``.

    The Processes page stores models on disk, while ownership is recorded on
    process-instance rows. This query keeps the owner filter tenant-scoped and
    works for the super-admin's all-tenant view without matching on a
    potentially duplicated username.
    """
    from m8flow_core.models.user import UserModel

    stmt = (
        select(ProcessInstanceModel.m8f_tenant_id, ProcessInstanceModel.process_model_identifier)
        .join(UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id)
        .where(UserModel.id == owner_id)
        .distinct()
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    return {
        (str(row_tenant_id), str(model_id))
        for row_tenant_id, model_id in session.execute(stmt)
    }


# What bpmn-js draws from: BPMN semantics and DI, xsi:type, and the bpmn.io
# colour attributes. Any other namespace (Spiff, Camunda, ...) is engine config.
_DIAGRAM_NAMESPACES = frozenset(
    {
        "http://www.omg.org/spec/BPMN/20100524/MODEL",
        "http://www.omg.org/spec/BPMN/20100524/DI",
        "http://www.omg.org/spec/DD/20100524/DC",
        "http://www.omg.org/spec/DD/20100524/DI",
        "http://www.w3.org/2001/XMLSchema-instance",
        "http://bpmn.io/schema/bpmn/biocolor/1.0",
        "http://www.omg.org/spec/BPMN/non-normative/color/1.0",
    }
)
# BPMN elements whose text is model logic (a script or expression), not shape.
_BPMN_LOGIC_TEXT_TAGS = frozenset(
    {
        "script",
        "conditionExpression",
        "completionCondition",
        "loopCardinality",
        "loopCondition",
        "activationCondition",
        "condition",
        "timeDate",
        "timeDuration",
        "timeCycle",
        "formalExpression",
        "messagePath",
        "dataPath",
        "transformation",
        "from",
        "to",
    }
)


def diagram_only_bpmn_xml(xml: str) -> str | None:
    """`xml` reduced to what bpmn-js draws, for instance readers without model-file
    read: shapes, ids, names and DI stay, so task-state markers still
    apply. Elements and attributes outside `_DIAGRAM_NAMESPACES` (wherever they
    sit, not only in `extensionElements`), comments and script/expression bodies
    go. Logic elements stay, emptied, so e.g. conditional-flow markers still
    render. None if `xml` is not a BPMN document that parses within lxml's
    default limits (no huge_tree) -- never the raw source.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True)
    try:
        root = etree.fromstring(xml.encode("utf-8"), parser)
    except etree.LxmlError:
        LOGGER.warning("Could not parse source_bpmn_xml for a diagram-only read.", exc_info=True)
        return None
    reference_prefixes: set[str] = set()
    target_namespace = root.get("targetNamespace")
    # Elements only: with entities unresolved, entity references are nodes too.
    for element in list(root.iter(etree.Element)):
        qname = etree.QName(element)
        if qname.namespace not in _DIAGRAM_NAMESPACES or qname.localname == "extensionElements":
            if element is root:
                return None
            element.getparent().remove(element)
            continue
        for attribute in list(element.attrib):
            namespace = etree.QName(attribute).namespace
            if namespace is not None and namespace not in _DIAGRAM_NAMESPACES:
                del element.attrib[attribute]
            elif attribute in {"processRef", "sourceRef", "targetRef", "messageRef"}:
                prefix, separator, _ = element.attrib[attribute].partition(":")
                if separator and target_namespace is not None and element.nsmap.get(prefix) == target_namespace:
                    reference_prefixes.add(prefix)
        if qname.localname in _BPMN_LOGIC_TEXT_TAGS:
            element.text = None
    etree.cleanup_namespaces(root, keep_ns_prefixes=list(reference_prefixes))
    return etree.tostring(root, encoding="unicode")


_BPMN_MODEL_NS = "http://www.omg.org/spec/BPMN/20100524/MODEL"
# Containers whose steps run in their own sub-workflow (event sub-processes are
# `subProcess triggeredByEvent="true"`; multi-instance is a child element).
# Not adHocSubProcess: Spiff 3's ad-hoc runtime fails as it starts
# (`data_objects` KeyError in BpmnProcessSpec.path_complete), so it never
# leaves steps to map.
_EMBEDDED_CONTAINER_TAGS = frozenset({"subProcess", "transaction"})
_COMPENSATION_HELPER_PREFIX = "__m8f_compensation_"


def _diagram_task_scopes(xml: str | None) -> set[str]:
    """Task-id prefixes core gives steps drawn in `xml` that run in their own
    sub-workflow: each embedded container's id, and each compensation handler's
    helper process. Empty if `xml` doesn't parse (those steps then show as not
    reached)."""
    if not xml:
        return set()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True)
    try:
        root = etree.fromstring(xml.encode("utf-8"), parser)
    except etree.LxmlError:
        return set()
    scopes = {
        element.get("id")
        for tag in _EMBEDDED_CONTAINER_TAGS
        for element in root.iter(f"{{{_BPMN_MODEL_NS}}}{tag}")
        if element.get("id")
    }
    # Core's compensation_parser names a handler's helper process
    # `__m8f_compensation_<handler id>` (suffixed, see `_in_scopes`). Both XML
    # boolean spellings mark a handler, as in core and the catalog.
    scopes.update(
        f"{_COMPENSATION_HELPER_PREFIX}{element.get('id')}"
        for element in root.iter(etree.Element)
        if element.get("isForCompensation") in {"true", "1"} and element.get("id")
    )
    return scopes


def _in_scopes(head: str, scopes: set[str]) -> bool:
    """Whether `head` is one of `scopes`. Core appends `_<n>` to a compensation
    helper's name when one of its generated ids is already taken, so a helper
    also matches with that suffix. Matching the wrong handler is harmless: the
    part after `::` is the real element id either way."""
    if head in scopes:
        return True
    base, _, suffix = head.rpartition("_")
    return base.startswith(_COMPENSATION_HELPER_PREFIX) and suffix.isdigit() and base in scopes


def _unqualified_identifier(identifier: str, scopes: set[str]) -> str:
    """`<scope>::<element id>` -> `<element id>` when `<scope>` is in `scopes`."""
    head, separator, rest = identifier.partition("::")
    return rest if separator and _in_scopes(head, scopes) else identifier


def get_instance_detail_for_designer(
    session: Session,
    *,
    tenant_id: str | None,
    process_instance_id: int,
    to_task_guid: str | None = None,
    bpmn_process_identifier: str | None = None,
) -> dict[str, Any] | None:
    """Process Instance detail (m8flow-designer): metadata + the source BPMN
    XML (for a bpmn-js diagram) + per-task runtime state, for live
    task-state highlighting on that diagram.

    `bpmn_xml` comes from the instance's own `BpmnProcessDefinitionModel.
    source_bpmn_xml` (the exact definition this instance was started
    from) — None if the instance predates definition tracking or the
    definition was removed; callers render metadata-only in that case.

    Task state: `TaskModel.state` (READY/WAITING/COMPLETED/ERROR/
    CANCELLED/TERMINATED, populated by m8flow_core's own
    services/workflow_runtime.py) joined to
    `TaskDefinitionModel.bpmn_identifier` — this join doesn't exist in m8flow_core's own
    query catalog (confirmed: `GetProcessInstanceQuery` returns only the
    bare `ProcessInstanceModel` row, no task list attached), so this is
    new, direct ORM code, not a core query wrapper.

    `to_task_guid` keeps only tasks that finished at or before that task
    (Spiff `last_state_change`); ApiError 404 if unknown, 400 unless it is
    COMPLETED/ERROR. `error_message` is the recorded message of the failure
    that put the instance in Error (see `_unhandled_error_message`), set only
    while the instance status is "error".

    Call activities: each CallActivity task carries `called_process_identifier`
    (its calledElement). Core stores the called child's tasks in this instance
    as `<child process id>::<element id>`. With `bpmn_process_identifier`, the
    detail is that child's: its BPMN XML and its tasks under their own element
    ids, plus `called_process`. Only a process this instance called is served
    (404 otherwise), so this can't read other models' BPMN.

    Containers: steps inside an embedded / transaction / event /
    multi-instance sub-process are stored as `<container id>::<element id>`,
    and a compensation handler's as `__m8f_compensation_<handler id>[_<n>]::...`.
    Both are returned under their element ids when that scope is drawn in the
    served diagram (see `_diagram_task_scopes`).
    """
    from m8flow_core.errors import CallActivityResolutionError
    from m8flow_core.services.call_activities import CallActivityContext
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.user import UserModel

    # tenant_id None == "all tenants": caller-verified super-admin only
    # (auth.resolve_read_tenant_id).
    stmt = (
        select(ProcessInstanceModel, UserModel.username)
        .outerjoin(UserModel, UserModel.id == ProcessInstanceModel.process_initiator_id)
        .where(ProcessInstanceModel.id == process_instance_id)
    )
    if tenant_id is not None:
        stmt = stmt.where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
    row = session.execute(stmt).first()
    if row is None:
        return None
    instance, username = row

    # The definition and task lookups below are re-keyed onto the instance's own
    # tenant when tenant_id is None -- never left unfiltered. An all-tenants read
    # still reads one instance's data, not a cross-tenant union.
    scope_tenant_id = tenant_id if tenant_id is not None else instance.m8f_tenant_id

    bpmn_xml: str | None = None
    if instance.bpmn_process_definition_id is not None:
        definition = session.get(BpmnProcessDefinitionModel, instance.bpmn_process_definition_id)
        if definition is not None and definition.m8f_tenant_id == scope_tenant_id:
            bpmn_xml = definition.source_bpmn_xml

    # `TaskDefinitionModel.properties_json["spec"]` is core implementation
    # metadata, not the durable BPMN contract. Read calledElement from the
    # instance's own definition so detail links keep working across core
    # releases that change how CallActivity properties are serialized.
    called_process_by_task_id: dict[str, str] = {}
    if bpmn_xml:
        try:
            root = etree.fromstring(
                bpmn_xml.encode("utf-8"),
                parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
            )
        except (etree.XMLSyntaxError, ValueError, TypeError):
            # A malformed legacy definition still has useful instance/task
            # metadata; leave called-process navigation unavailable.
            root = None
        if root is not None:
            for element in root.iter():
                # lxml represents comments and processing instructions with
                # non-string tags; only BPMN elements have QName tags.
                if not isinstance(element.tag, str) or etree.QName(element).localname != "callActivity":
                    continue
                task_id = element.get("id")
                called_element = element.get("calledElement")
                if task_id and called_element:
                    # BPMN declares calledElement as a QName. The called process
                    # is resolved by its BPMN id, which is the local part.
                    called_process_by_task_id[task_id] = called_element.rsplit(":", 1)[-1]

    # Core qualifies registry ids by the root participant. The diagram still
    # uses XML element ids and the existing child-process qualification.
    collaboration_prefix = ""
    if getattr(instance, "collaboration_correlation_key", None) is not None:
        state = json.loads(instance.workflow_state_json or "{}")
        root_process_id = (state.get("spec") or {}).get("name")
        if isinstance(root_process_id, str):
            collaboration_prefix = f"{root_process_id}::"

    task_rows = session.execute(
        select(
            TaskModel.guid,
            TaskDefinitionModel.bpmn_identifier,
            TaskDefinitionModel.bpmn_name,
            TaskDefinitionModel.typename,
            TaskModel.state,
            TaskModel.properties_json,
            TaskDefinitionModel.properties_json,
        )
        .join(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .where(
            TaskModel.process_instance_id == process_instance_id,
            TaskModel.m8f_tenant_id == scope_tenant_id,
        )
    ).all()
    if not task_rows:
        task_rows = _task_rows_from_workflow_state(instance.workflow_state_json)
    # Spiff may mark the throwing service task TERMINATED while unwinding the
    # process after a connector exception. The host records an explicit,
    # task-scoped task_failed event for that same element; use that durable
    # failure fact for the diagram instead of rendering the failed node as
    # cancelled.
    failed_task_guids = set(
        session.scalars(
            select(ProcessInstanceEventModel.task_guid).where(
                ProcessInstanceEventModel.process_instance_id == process_instance_id,
                ProcessInstanceEventModel.m8f_tenant_id == scope_tenant_id,
                ProcessInstanceEventModel.event_type == "task_failed",
                ProcessInstanceEventModel.task_guid.is_not(None),
            )
        ).all()
    )
    tasks = []
    for guid, bpmn_identifier, bpmn_name, typename, state, properties_json, definition_json in task_rows:
        diagram_identifier = bpmn_identifier.removeprefix(collaboration_prefix)
        called_process_identifier = called_process_by_task_id.get(diagram_identifier)
        diagram_state = state
        if guid in failed_task_guids and state != "COMPLETED":
            diagram_state = "ERROR"
        if called_process_identifier is None and "CallActivity" in str(typename):
            # Keep compatibility for instances whose source BPMN is no longer
            # available, or for core releases that store the called process in
            # the task definition metadata.
            called_process_identifier = (definition_json or {}).get("spec")
        tasks.append(
            {
                "guid": guid,
                "task_run_id": str(guid) if guid is not None else None,
                "bpmn_identifier": diagram_identifier,
                "bpmn_name": bpmn_name,
                "typename": typename,
                # A task can have an earlier task_failed event and later
                # complete after a manual retry. Keep the failure in the event
                # history, but let the task row's current completed state win
                # for the diagram and active failed-task panel.
                "state": diagram_state,
                "last_state_change": _last_state_change(properties_json),
                "called_process_identifier": called_process_identifier,
            }
        )
    called_process_identifiers = {task["called_process_identifier"] for task in tasks} - {None}

    if to_task_guid is not None:
        # "As of this task": only tasks that had finished by the time it did
        # (legacy parity -- READY-at-the-time tasks aren't reconstructable).
        target = next((t for t in tasks if t["guid"] == to_task_guid), None)
        if target is None:
            raise ApiError("not_found", "Task not found for this process instance", 404)
        cutoff = target["last_state_change"]
        if target["state"] not in {"COMPLETED", "ERROR"} or cutoff is None:
            raise ApiError(
                "task_cannot_be_viewed_at",
                "Only completed or failed tasks can be viewed at a point in time",
                400,
            )
        tasks = [
            t
            for t in tasks
            if t["state"] in _TERMINAL_TASK_STATES
            and t["last_state_change"] is not None
            and t["last_state_change"] <= cutoff
        ]

    called_process = None
    if bpmn_process_identifier is not None:
        if bpmn_process_identifier not in called_process_identifiers:
            raise ApiError("not_found", "Called process not found for this process instance", 404)
        pinned = called_release_file(
            session, tenant_id=scope_tenant_id, instance_id=instance.id, process_id=bpmn_process_identifier,
        )
        if pinned is not None:
            from m8flow_backend.catalog import versioned

            entry, file_name = pinned
            bpmn_xml = versioned.bpmn_xml(entry.contents, file_name)
            child_model_id = entry.model_id
        else:
            try:
                child_definition = _call_activity_resolver(session, definitions=True)(
                    CallActivityContext(
                        tenant_id=scope_tenant_id,
                        called_element=bpmn_process_identifier,
                        parent_process_instance_id=instance.id,
                        parent_process_definition_id=instance.bpmn_process_definition_id,
                    )
                )
            except CallActivityResolutionError as exc:
                raise ApiError("not_found", "The called process diagram is not available", 404) from exc
            bpmn_xml = child_definition.source_bpmn_xml
            child_model_id = child_definition.process_model_identifier
        called_process = {
            "bpmn_process_identifier": bpmn_process_identifier,
            "process_model_identifier": child_model_id,
        }
        # The called process's own rows, plus the rows of its own embedded
        # containers (qualified by the container, not by the called process).
        child_scopes = _diagram_task_scopes(bpmn_xml) | {bpmn_process_identifier}
        tasks = [
            {**task, "bpmn_identifier": _unqualified_identifier(task["bpmn_identifier"], child_scopes)}
            for task in tasks
            if _in_scopes(task["bpmn_identifier"].partition("::")[0], child_scopes)
        ]
    else:
        # Steps inside an embedded / transaction / event / multi-instance
        # sub-process or a compensation handler: core names them
        # `<scope>::<element id>`; the diagram knows them by element id.
        scopes = _diagram_task_scopes(bpmn_xml)
        tasks = [
            {**task, "bpmn_identifier": _unqualified_identifier(task["bpmn_identifier"], scopes)}
            for task in tasks
        ]

    error_message = None
    has_failed_compensation = False
    has_failed_cancel = False
    if instance.status == ProcessInstanceStatus.error.value:
        has_failed_compensation = _has_failed_compensation(
            session, tenant_id=scope_tenant_id, process_instance_id=process_instance_id
        )
        has_failed_cancel = bool(
            session.scalar(select(_has_failed_cancel()).where(ProcessInstanceModel.id == process_instance_id))
        )
        error_message = _unhandled_error_message(
            session, tenant_id=scope_tenant_id, process_instance_id=process_instance_id
        )
        if error_message is None:
            error_message = _latest_failed_task_retry_message(
                session, tenant_id=scope_tenant_id, process_instance_id=process_instance_id
            )
        if error_message is None and has_failed_compensation:
            error_message = "A compensation handler failed. Resolve the cause before retrying."

    return {
        "id": instance.id,
        "tenant_id": instance.m8f_tenant_id,
        "process_model_identifier": instance.process_model_identifier,
        "process_model_display_name": _display_name_for_row(instance, {}),
        "status": instance.status,
        "started_by": _started_by_display_name(username),
        "started_at": _iso_datetime(instance.started_at),
        "ended_at": _iso_datetime(instance.ended_at),
        "updated_at": _iso_datetime(instance.updated_at),
        "last_milestone_bpmn_name": instance.last_milestone_bpmn_name,
        "bpmn_xml": bpmn_xml,
        "tasks": tasks,
        "called_process": called_process,
        "error_message": error_message,
        "has_failed_compensation": has_failed_compensation and _compensation_only_retry_command() is not None,
        "has_failed_cancel": has_failed_cancel,
    }


# SpiffWorkflow's TaskState values, as core's serializer stores them; the host
# must not import SpiffWorkflow to look them up.
_SPIFF_TASK_STATE_NAMES = {
    1: "MAYBE",
    2: "LIKELY",
    4: "FUTURE",
    8: "WAITING",
    16: "READY",
    32: "STARTED",
    64: "COMPLETED",
    128: "ERROR",
    256: "CANCELLED",
}


def _task_rows_from_workflow_state(raw: str | None) -> list[tuple[Any, ...]]:
    """Diagram rows read from core's workflow snapshot, shaped like the task-row
    query in ``get_instance_detail_for_designer``.

    A failure while starting saves the snapshot but no task rows, so without
    this the diagram showed nowhere it failed. Identifiers follow core's task
    rows: the task spec name, as ``<subprocess spec>::<task spec>`` inside a
    sub-process.
    """
    if not raw or not isinstance(raw, (str, bytes)):
        return []
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        # A corrupt snapshot must not break the designer: show no tasks.
        LOGGER.debug("Ignoring a workflow snapshot that is not valid JSON")
        return []

    def _dict(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    state = _dict(state)
    scopes = [(_dict(state.get("tasks")), _dict(_dict(state.get("spec")).get("task_specs")), None)]
    subprocess_specs = _dict(state.get("subprocess_specs"))
    for subprocess in _dict(state.get("subprocesses")).values():
        subprocess = _dict(subprocess)
        spec_name = subprocess.get("spec")
        task_specs = _dict(_dict(subprocess_specs.get(spec_name)).get("task_specs"))
        scopes.append((_dict(subprocess.get("tasks")), task_specs, spec_name))
    rows: list[tuple[Any, ...]] = []
    for tasks, task_specs, prefix in scopes:
        for guid, task in tasks.items():
            if not isinstance(task, dict):
                continue
            name = task.get("task_spec")
            if not isinstance(name, str) or not name:
                continue
            spec = _dict(task_specs.get(name))
            rows.append(
                (
                    guid,
                    f"{prefix}::{name}" if prefix else name,
                    spec.get("bpmn_name"),
                    spec.get("typename"),
                    _SPIFF_TASK_STATE_NAMES.get(task.get("state")),
                    task,
                    spec,
                )
            )
    return rows


def _task_data_from_workflow_state(instance: ProcessInstanceModel | None, task_guid: str) -> dict[str, Any]:
    """A task's own data as SpiffWorkflow holds it -- what SpiffArena showed per
    task: what was in scope at that task plus what it set, never later steps'
    values. Core's task rows keep ``{}`` because the serializer stores each task's
    data as a delta on its parent's, so replay the deltas the way its
    ``TaskConverter.from_dict`` does, from the nearest task holding full data (a
    workflow or subprocess root)."""
    raw = instance.workflow_state_json if instance is not None else None
    if not raw:
        return {}
    state = json.loads(raw)
    for workflow_state in (state, *(state.get("subprocesses") or {}).values()):
        tasks = workflow_state.get("tasks") or {}
        chain = []
        guid = task_guid
        while guid in tasks:
            chain.append(tasks[guid])
            guid = tasks[guid].get("parent")
        if not chain:
            continue
        data: dict[str, Any] = dict(chain[-1].get("data") or {})
        for task in reversed(chain[:-1]):
            delta = task.get("delta")
            if not delta:
                data = dict(task.get("data") or {})
                continue
            data = {**data, **(delta.get("updates") or {})}
            for key in delta.get("deletions") or ():
                data.pop(key, None)
        return data
    return {}


def _snapshot_task_for_designer(
    session: Session, *, tenant_id: str, process_instance_id: int, task_guid: str
) -> dict[str, Any] | None:
    """The diagram task modal for an instance whose start failed: its tasks
    exist only in core's snapshot (see ``_task_rows_from_workflow_state``)."""
    instance = session.get(ProcessInstanceModel, process_instance_id)
    if instance is None or instance.m8f_tenant_id != tenant_id:
        return None
    for guid, bpmn_identifier, bpmn_name, typename, state, task, _spec in _task_rows_from_workflow_state(
        instance.workflow_state_json
    ):
        if guid == task_guid:
            return {
                "guid": guid,
                "bpmn_identifier": bpmn_identifier,
                "bpmn_name": bpmn_name,
                "typename": typename,
                "state": state,
                "last_state_change": _last_state_change(task),
                "data": _task_data_from_workflow_state(instance, guid),
            }
    return None


def get_instance_task_for_designer(
    session: Session, *, tenant_id: str, process_instance_id: int, task_guid: str
) -> dict[str, Any] | None:
    """One runtime task of an instance plus its own data, for the diagram task
    modal. None unless the task belongs to this instance and tenant."""
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    row = session.execute(
        select(
            TaskModel,
            TaskDefinitionModel.bpmn_identifier,
            TaskDefinitionModel.bpmn_name,
            TaskDefinitionModel.typename,
        )
        .join(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .where(
            TaskModel.guid == task_guid,
            TaskModel.process_instance_id == process_instance_id,
            TaskModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    if row is None:
        return _snapshot_task_for_designer(
            session, tenant_id=tenant_id, process_instance_id=process_instance_id, task_guid=task_guid
        )
    task, bpmn_identifier, bpmn_name, typename = row
    data = _task_data(session, tenant_id=tenant_id, task_guid=task.guid) or _task_data_from_workflow_state(
        session.get(ProcessInstanceModel, process_instance_id), task.guid
    )
    return {
        "guid": task.guid,
        "bpmn_identifier": bpmn_identifier,
        "bpmn_name": bpmn_name,
        "typename": typename,
        "state": task.state,
        "last_state_change": _last_state_change(task.properties_json),
        "data": data,
    }


def list_human_tasks_for_instance(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> list[dict[str, Any]]:
    """Approval chain for every work item in the process instance."""
    from sqlalchemy.orm import aliased

    from m8flow_core.models.user import UserModel

    owner = aliased(UserModel)
    completer = aliased(UserModel)
    stmt = (
        select(WorkItemModel, owner.display_name, owner.username, completer.display_name, completer.username)
        .outerjoin(owner, owner.id == WorkItemModel.actual_owner_id)
        .outerjoin(completer, completer.id == WorkItemModel.completed_by_user_id)
        .where(
            WorkItemModel.process_instance_id == process_instance_id,
            WorkItemModel.m8f_tenant_id == tenant_id,
        )
        .order_by(WorkItemModel.created_at, WorkItemModel.id)
    )
    rows: list[dict[str, Any]] = []
    for (
        work_item,
        owner_display,
        owner_username,
        completer_display,
        completer_username,
    ) in session.execute(stmt):
        owner_name = owner_display or owner_username
        completer_name = completer_display or completer_username
        completed = work_item.completed
        task_status = work_item.task_status
        updated_at = work_item.updated_at
        rows.append(
            {
                "name": owner_name or completer_name,
                "status": task_status,
                "completed": completed,
                "is_current": not completed,
                "lane_name": work_item.lane_name,
                "completed_at": _iso_datetime(updated_at) if completed else None,
            }
        )
    return rows


def list_instance_events(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> list[dict[str, Any]]:
    """Activity feed for a process instance: the real, ordered event log
    (`ProcessInstanceEventModel`), oldest-first. Uses core's native
    `occurred_at` timestamp for ordering and response serialization.

    `actor_name` resolves the event's user via an outer join (None for system
    events with no user). `task_title` comes from the matching core task
    definition; event rows no longer depend on the removed human-task table.
    """
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.user import UserModel

    stmt = (
        select(
            ProcessInstanceEventModel,
            UserModel.display_name,
            UserModel.username,
            TaskDefinitionModel.bpmn_name.label("task_title"),
        )
        .outerjoin(UserModel, UserModel.id == ProcessInstanceEventModel.user_id)
        .outerjoin(
            TaskModel,
            (TaskModel.guid == ProcessInstanceEventModel.task_guid)
            & (TaskModel.process_instance_id == process_instance_id)
            & (TaskModel.m8f_tenant_id == tenant_id),
        )
        .outerjoin(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .where(
            ProcessInstanceEventModel.process_instance_id == process_instance_id,
            ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
        )
        .order_by(ProcessInstanceEventModel.occurred_at, ProcessInstanceEventModel.id)
    )
    event_rows = session.execute(stmt).all()
    assignment_names = _assignment_event_names(session, (row[0].assignment for row in event_rows))
    rows: list[dict[str, Any]] = []
    for event, actor_display, actor_username, task_title in event_rows:
        rows.append(
            {
                "event_type": event.event_type,
                **_assignment_event_details(event, assignment_names),
                "category": _event_category(event),
                "actor_name": actor_display or actor_username,
                "occurred_at": _iso_datetime(event.occurred_at),
                "task_guid": event.task_guid,
                "task_title": task_title,
            }
        )
    return rows


def _assignment_event_names(session, assignments):
    ids = {
        assignment[key]
        for assignment in assignments if assignment
        for key in ("from_user_id", "to_user_id")
        if assignment.get(key) is not None
    }
    return _user_display_names(session, ids)


def _user_display_names(session, ids):
    from m8flow_core.models.user import UserModel

    if not ids:
        return {}
    return {
        user_id: name or username
        for user_id, name, username in session.execute(
            select(UserModel.id, UserModel.display_name, UserModel.username).where(UserModel.id.in_(ids))
        )
    }


def _assignment_event_details(event, names):
    if event.assignment is None:
        return {}
    return {
        "id": event.id,
        "assignment": {
            **event.assignment,
            "from_name": names.get(event.assignment.get("from_user_id")),
            "to_name": names.get(event.assignment.get("to_user_id")),
        },
    }


# Spiff's own bookkeeping tasks (workflow/subprocess root Start and End, the
# end join, and SpiffWorkflow 3.x's boundary/start-event split+join specs) --
# not BPMN elements, never shown as events.
_SPIFF_INTERNAL_TASK_TYPES = frozenset(
    {
        "BpmnStartTask",
        "SimpleBpmnTask",
        "_EndJoin",
        "BoundaryEventSplit",
        "BoundaryEventJoin",
        "StartEventSplit",
        "StartEventJoin",
    }
)
_TASK_EVENT_BY_STATE = {"COMPLETED": "task_completed", "ERROR": "task_failed", "CANCELLED": "task_cancelled"}


def list_instance_events_for_designer(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    event_type: str | None = None,
    task_type: str | None = None,
    page: int = 1,
    per_page: int = 50,
) -> dict[str, Any]:
    """Events tab for process instance detail, oldest-first.

    Core's event log only records instance lifecycle, human-task completion and
    service-task failure, so every other BPMN task (script, service, start/end
    events, gateways) is synthesized from its terminal ``task`` row, stamped
    with Spiff's ``last_state_change`` (``id`` None). A task that already has a
    real event of the same type is not duplicated. Failed rows carry the
    host-recorded service-task error text. ``filter_options`` describe the
    unfiltered log. Task Review keeps the slim ``list_instance_events``.
    """
    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.user import UserModel

    task_columns = (
        BpmnProcessDefinitionModel.bpmn_identifier,
        TaskDefinitionModel.bpmn_name,
        TaskDefinitionModel.bpmn_identifier,
        TaskDefinitionModel.typename,
    )
    event_stmt = (
        select(ProcessInstanceEventModel, UserModel.display_name, UserModel.username, *task_columns)
        .outerjoin(UserModel, UserModel.id == ProcessInstanceEventModel.user_id)
        .outerjoin(
            TaskModel,
            (TaskModel.guid == ProcessInstanceEventModel.task_guid)
            & (TaskModel.m8f_tenant_id == tenant_id)
            & (TaskModel.process_instance_id == process_instance_id),
        )
        .outerjoin(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .outerjoin(BpmnProcessModel, BpmnProcessModel.id == TaskModel.bpmn_process_id)
        .outerjoin(
            BpmnProcessDefinitionModel,
            BpmnProcessDefinitionModel.id == BpmnProcessModel.bpmn_process_definition_id,
        )
        .where(
            ProcessInstanceEventModel.process_instance_id == process_instance_id,
            ProcessInstanceEventModel.m8f_tenant_id == tenant_id,
        )
    )
    task_stmt = (
        select(TaskModel, *task_columns)
        .join(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .outerjoin(BpmnProcessModel, BpmnProcessModel.id == TaskModel.bpmn_process_id)
        .outerjoin(
            BpmnProcessDefinitionModel,
            BpmnProcessDefinitionModel.id == BpmnProcessModel.bpmn_process_definition_id,
        )
        .where(
            TaskModel.process_instance_id == process_instance_id,
            TaskModel.m8f_tenant_id == tenant_id,
            TaskModel.state.in_(tuple(_TASK_EVENT_BY_STATE)),
            TaskDefinitionModel.typename.notin_(_SPIFF_INTERNAL_TASK_TYPES),
        )
    )

    errors = list_instance_errors(session, tenant_id=tenant_id, process_instance_id=process_instance_id)
    error_by_guid = dict(errors)  # for task_failed rows synthesized from task state (no event id)
    message_by_event, _ = _failure_messages(
        session, tenant_id=tenant_id, process_instance_id=process_instance_id
    )

    event_rows = session.execute(event_stmt).all()
    assignment_names = _assignment_event_names(session, (row[0].assignment for row in event_rows))
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str]] = set()
    for event, actor_display, actor_username, bpmn_process, task_name, task_identifier, task_type_ in event_rows:
        seen.add((event.task_guid, event.event_type))
        rows.append(
            {
                "id": event.id,
                "task_guid": event.task_guid,
                "bpmn_process": bpmn_process,
                "task_name": task_name,
                "task_identifier": task_identifier,
                "task_type": task_type_,
                "event_type": event.event_type,
                **_assignment_event_details(event, assignment_names),
                "category": _event_category(event),
                "user": actor_display or actor_username or "system",
                "occurred_at": _iso_datetime(event.occurred_at),
            }
        )
        if event.event_type == "process_instance_cancel_requested":
            rows[-1]["reason"] = latest_cancel_reason(
                session, tenant_id=tenant_id, process_instance_id=process_instance_id
            )
    for task, bpmn_process, task_name, task_identifier, task_type_ in session.execute(task_stmt):
        synthesized_type = _TASK_EVENT_BY_STATE[task.state]
        if (task.guid, synthesized_type) in seen:
            continue
        rows.append(
            {
                "id": None,
                "task_guid": task.guid,
                "bpmn_process": bpmn_process,
                "task_name": task_name,
                "task_identifier": task_identifier,
                "task_type": task_type_,
                "event_type": synthesized_type,
                "category": _category_for_event_type(synthesized_type),
                "user": "system",
                "occurred_at": _iso_epoch(_last_state_change(task.properties_json)),
            }
        )

    retry_rows = session.execute(
        select(
            TaskRetryAttemptModel,
            UserModel.display_name,
            UserModel.username,
            *task_columns,
        )
        .outerjoin(UserModel, UserModel.id == TaskRetryAttemptModel.actor_user_id)
        .outerjoin(
            TaskModel,
            (TaskModel.guid == TaskRetryAttemptModel.task_run_id)
            & (TaskModel.m8f_tenant_id == tenant_id)
            & (TaskModel.process_instance_id == process_instance_id),
        )
        .outerjoin(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .outerjoin(BpmnProcessModel, BpmnProcessModel.id == TaskModel.bpmn_process_id)
        .outerjoin(
            BpmnProcessDefinitionModel,
            BpmnProcessDefinitionModel.id == BpmnProcessModel.bpmn_process_definition_id,
        )
        .where(
            TaskRetryAttemptModel.m8f_tenant_id == tenant_id,
            TaskRetryAttemptModel.process_instance_id == process_instance_id,
        )
        .order_by(TaskRetryAttemptModel.started_at, TaskRetryAttemptModel.id)
    ).all()
    for attempt, actor_display, actor_username, bpmn_process, task_name, task_identifier, task_type_ in retry_rows:
        rows.append(
            {
                "id": None,
                "task_guid": attempt.task_run_id,
                "bpmn_process": bpmn_process,
                "task_name": task_name,
                "task_identifier": task_identifier,
                "task_type": task_type_,
                "event_type": f"task_retry_{attempt.outcome}",
                "category": "task",
                "user": actor_display or actor_username or "system",
                "occurred_at": _iso_datetime(attempt.finished_at or attempt.started_at),
                "error_message": (
                    _sanitize_automatic_step_failure_detail(attempt.failure_message)
                    if attempt.failure_message
                    else None
                ),
                "retry_attempt_number": attempt.attempt_number,
                "retry_outcome": attempt.outcome,
            }
        )

    for row in rows:
        if row["event_type"] == "task_failed":
            row["error_message"] = (
                message_by_event.get(row["id"])
                if row["id"] is not None
                else error_by_guid.get(row["task_guid"])
            )
        elif row["event_type"] == "process_instance_error":
            row["error_message"] = message_by_event.get(row["id"])
        elif not row["event_type"].startswith("task_retry_"):
            row["error_message"] = None

    # ponytail: merge/filter/paginate in Python -- fine for hundreds of tasks per
    # instance; push into a SQL UNION ALL with LIMIT/OFFSET if instances get huge.
    rows.sort(
        key=lambda r: (
            r["occurred_at"] is None,
            datetime.fromisoformat(r["occurred_at"]) if r["occurred_at"] else datetime.min.replace(tzinfo=timezone.utc),
            r["id"] is None,
            r["id"] or 0,
            r.get("retry_attempt_number") or 0,
        )
    )
    filter_options = {
        "event_types": sorted({r["event_type"] for r in rows}),
        "task_types": sorted({r["task_type"] for r in rows if r["task_type"]}),
    }
    if event_type:
        rows = [r for r in rows if r["event_type"] == event_type]
    if task_type:
        rows = [r for r in rows if r["task_type"] == task_type]

    total = len(rows)
    start = (page - 1) * per_page
    page_rows = rows[start : start + per_page]
    return {
        "results": page_rows,
        "pagination": {
            "count": len(page_rows),
            "total": total,
            "pages": math.ceil(total / per_page) if total else 0,
        },
        "filter_options": filter_options,
    }


def list_instance_milestones_for_designer(
    session: Session, *, tenant_id: str, process_instance_id: int
) -> list[dict[str, Any]]:
    """Milestones tab: zero or one current row from ``last_milestone_bpmn_name``.
    Not a history. Timestamp is instance start (when the column is written).
    Bpmn process is the definition identifier, not the catalog path.
    """
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    instance = session.scalars(
        select(ProcessInstanceModel).where(
            ProcessInstanceModel.id == process_instance_id,
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    if instance is None:
        return []
    milestone = (instance.last_milestone_bpmn_name or "").strip()
    if not milestone:
        return []

    bpmn_process: str | None = None
    if instance.bpmn_process_definition_id is not None:
        definition = session.get(BpmnProcessDefinitionModel, instance.bpmn_process_definition_id)
        if definition is not None and definition.m8f_tenant_id == tenant_id:
            bpmn_process = definition.bpmn_identifier

    return [
        {
            "milestone": milestone,
            "bpmn_process": bpmn_process,
            "started_at": _iso_datetime(instance.started_at),
        }
    ]


def list_pending_tasks_for_user(
    session: Session,
    *,
    tenant_id: str | None,
    user_id: int,
    limit: int = 10,
    offset: int = 0,
    sort: str | None = None,
    assignment: str = "all",
    include_candidates: bool = True,
) -> list[WorkItemModel]:
    """Home "My tasks" and Task Review inbox support (``offset`` pages it). Same assignment-exists-subquery filter as
    count_pending_tasks / GetPendingTasksQuery -- NOT a wrapper around
    list_pending_tasks_for_super_admin (that returns every pending task for
    every user). tenant_id=None means all tenants for this one user_id
    (caller-verified super-admin-only). Default order is by id, matching
    Core work-item query ordering; sort="newest" /
    "oldest" (Home, Task Review) orders by created time instead. Excludes tasks on
    suspended instances.
    """
    # tenant_id=None (all tenants) is caller-verified-super-admin-only --
    # see count_active_process_instances for why this isn't re-checked here.
    capped = max(1, min(int(limit), 100))
    stmt = (
        select(WorkItemModel)
        .join(ProcessInstanceModel, ProcessInstanceModel.id == WorkItemModel.process_instance_id)
        .where(
            WorkItemModel.completed.is_(False),
            ProcessInstanceModel.status != ProcessInstanceStatus.suspended.value,
        )
    )
    exists_clause = select(1).where(
        WorkItemUserModel.work_item_id == WorkItemModel.id,
        WorkItemUserModel.user_id == user_id,
    )
    if tenant_id is not None:
        stmt = stmt.where(WorkItemModel.m8f_tenant_id == tenant_id)
        exists_clause = exists_clause.where(WorkItemUserModel.m8f_tenant_id == tenant_id)
    order_by = {
        "newest": (WorkItemModel.created_at.desc(), WorkItemModel.id.desc()),
        "oldest": (WorkItemModel.created_at, WorkItemModel.id),
    }.get(sort or "", (WorkItemModel.id,))
    stmt = stmt.where(
        _task_inbox_filter(user_id, exists_clause, assignment, include_candidates)
    ).order_by(*order_by).limit(capped).offset(max(0, offset))
    return list(session.scalars(stmt))


def _task_inbox_filter(user_id, candidates, assignment, include_candidates):
    owner_id = WorkItemModel.actual_owner_id
    if assignment == "team":
        # Every open task in the (caller-verified) tenant scope.
        return sa_true()
    if assignment == "mine" or not include_candidates:
        return (owner_id == user_id) & (assignment != "unassigned")
    if assignment == "unassigned":
        return owner_id.is_(None) & exists(candidates)
    return (owner_id == user_id) | exists(candidates)


def list_completable_tasks_for_designer(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> list[dict[str, Any]]:
    """Tasks I can complete: incomplete human tasks on this instance where
    ``user_id`` is a candidate. Not ``list_human_tasks_for_instance`` (that
    is the approval chain: owner ``name``, every task). Same
    assignment-exists filter as ``list_pending_tasks_for_user``, plus
    ``process_instance_id``. Oldest-first. Empty when the instance is
    suspended — those tasks are not completable until resume.
    """
    instance = session.scalars(
        select(ProcessInstanceModel).where(
            ProcessInstanceModel.id == process_instance_id,
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    if instance is not None and instance.status == ProcessInstanceStatus.suspended.value:
        return []

    exists_clause = select(1).where(
        WorkItemUserModel.work_item_id == WorkItemModel.id,
        WorkItemUserModel.user_id == user_id,
        WorkItemUserModel.m8f_tenant_id == tenant_id,
    )
    stmt = (
        select(WorkItemModel)
        .where(
            WorkItemModel.m8f_tenant_id == tenant_id,
            WorkItemModel.process_instance_id == process_instance_id,
            WorkItemModel.completed.is_(False),
            exists(exists_clause),
        )
        .order_by(WorkItemModel.created_at, WorkItemModel.id)
    )
    tasks = list(session.scalars(stmt))
    waiting = _waiting_for(session, tenant_id=tenant_id, tasks=tasks)
    return [_open_task_row(task, waiting[task.id]) for task in tasks]


def list_pending_tasks_for_designer(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> list[dict[str, Any]]:
    """Pending tasks: every incomplete human task on this instance, whoever
    it is assigned to, with ``waiting_for`` and ``can_complete`` (caller is a
    candidate). Oldest-first. Empty when the instance is suspended, like
    ``list_completable_tasks_for_designer``.
    """
    instance = session.scalars(
        select(ProcessInstanceModel).where(
            ProcessInstanceModel.id == process_instance_id,
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    if instance is not None and instance.status == ProcessInstanceStatus.suspended.value:
        return []

    stmt = (
        select(WorkItemModel, exists(_candidate_clause(tenant_id, user_id)))
        .where(
            WorkItemModel.m8f_tenant_id == tenant_id,
            WorkItemModel.process_instance_id == process_instance_id,
            WorkItemModel.completed.is_(False),
        )
        .order_by(WorkItemModel.created_at, WorkItemModel.id)
    )
    pairs = list(session.execute(stmt))
    waiting = _waiting_for(session, tenant_id=tenant_id, tasks=[task for task, _ in pairs])
    return [
        {**_open_task_row(task, waiting[task.id]), "can_complete": bool(can_complete)}
        for task, can_complete in pairs
    ]


def is_task_candidate(session: Session, *, tenant_id: str, work_item_id: int, user_id: int) -> bool:
    """Whether ``user_id`` is a candidate for the task. Completed tasks count:
    the assignment outlives completion, as in instance visibility (``_assigned_to``).
    """
    return bool(
        session.scalar(
            select(
                exists().where(
                    WorkItemUserModel.work_item_id == work_item_id,
                    WorkItemUserModel.user_id == user_id,
                    WorkItemUserModel.m8f_tenant_id == tenant_id,
                )
            )
        )
    )


def _candidate_clause(tenant_id: str, user_id: int):
    return select(1).where(
        WorkItemUserModel.work_item_id == WorkItemModel.id,
        WorkItemUserModel.user_id == user_id,
        WorkItemUserModel.m8f_tenant_id == tenant_id,
    )


def _open_task_row(task: WorkItemModel, waiting_for: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task.id,
        "task_title": task.task_title,
        "task_name": task.task_name,
        "lane_name": task.lane_name,
        "waiting_for": waiting_for,
    }


def _waiting_for(
    session: Session, *, tenant_id: str, tasks: list[WorkItemModel]
) -> dict[int, dict[str, Any]]:
    """Human task id -> who it is waiting for: ``{type, label, usernames}``.
    type is ``user`` (claimed, or a single candidate), ``group`` (lane group;
    groups carry the role permissions), ``initiator``, ``users`` (several
    candidates, no lane group) or ``unassigned``. Two batched queries.
    """
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.user import UserModel

    if not tasks:
        return {}
    task_ids = [task.id for task in tasks]
    candidates: dict[int, list[tuple[int, str, str | None]]] = {}
    for task_id, uid, display_name, username, added_by in session.execute(
        select(
            WorkItemUserModel.work_item_id,
            UserModel.id,
            UserModel.display_name,
            UserModel.username,
            WorkItemUserModel.added_by,
        )
        .join(UserModel, UserModel.id == WorkItemUserModel.user_id)
        .where(
            WorkItemUserModel.work_item_id.in_(task_ids),
            WorkItemUserModel.m8f_tenant_id == tenant_id,
        )
        .order_by(UserModel.username)
    ):
        candidates.setdefault(task_id, []).append((uid, display_name or username, added_by))

    group_ids = {task.lane_assignment_id for task in tasks if task.lane_assignment_id}
    group_name_by_id = (
        {
            gid: name
            for gid, name in session.execute(
                select(GroupModel.id, GroupModel.name).where(GroupModel.id.in_(group_ids))
            )
        }
        if group_ids
        else {}
    )

    owner_names = _user_display_names(
        session, {task.actual_owner_id for task in tasks if task.actual_owner_id is not None}
    )
    out: dict[int, dict[str, Any]] = {}
    for task in tasks:
        rows = candidates.get(task.id, [])
        names = [name for _, name, _ in rows]
        owner = owner_names.get(task.actual_owner_id)
        if task.actual_owner_id and owner:
            out[task.id] = {"type": "user", "label": owner, "usernames": [owner]}
        elif task.lane_assignment_id in group_name_by_id:
            label = task.lane_name or group_name_by_id[task.lane_assignment_id]
            out[task.id] = {"type": "group", "label": label, "usernames": names}
        elif rows and all(added_by == "process_initiator" for _, _, added_by in rows):
            out[task.id] = {"type": "initiator", "label": names[0], "usernames": names}
        elif len(rows) == 1:
            out[task.id] = {"type": "user", "label": names[0], "usernames": names}
        elif rows:
            out[task.id] = {"type": "users", "label": f"{len(rows)} users", "usernames": names}
        else:
            out[task.id] = {"type": "unassigned", "label": "Unassigned", "usernames": []}
    return out


def list_completed_tasks_for_designer(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    user_id: int,
) -> dict[str, list[dict[str, Any]]]:
    """Tasks tab: completed human tasks on this instance. Not
    ``list_human_tasks_for_instance`` (that is the approval chain: owner
    ``name``, every task). Task is title + name; Completed by is the
    completer person (display_name or username), never the owner ``name``.
    ``completed_by_me`` is ``completed_by_user_id == user_id``. Oldest-first
    by ``updated_at``, then id. The response uses that updated timestamp.
    """
    from sqlalchemy.orm import aliased

    from m8flow_core.models.user import UserModel

    completer = aliased(UserModel)
    stmt = (
        select(WorkItemModel, completer.display_name, completer.username)
        .outerjoin(
            completer,
            completer.id == WorkItemModel.completed_by_user_id,
        )
        .where(
            WorkItemModel.m8f_tenant_id == tenant_id,
            WorkItemModel.process_instance_id == process_instance_id,
            WorkItemModel.completed.is_(True),
        )
        .order_by(WorkItemModel.updated_at, WorkItemModel.id)
    )
    all_completed: list[dict[str, Any]] = []
    completed_by_me: list[dict[str, Any]] = []
    for task, completer_display, completer_username in session.execute(stmt):
        completed_by_user_id = task.completed_by_user_id
        updated_at = task.updated_at
        row = {
            "id": task.id,
            "task_title": task.task_title,
            "task_name": task.task_name,
            "completed_by": completer_display or completer_username,
            "updated_at": _iso_datetime(updated_at),
        }
        all_completed.append(row)
        if completed_by_user_id == user_id:
            completed_by_me.append(row)
    return {"completed_by_me": completed_by_me, "all_completed": all_completed}


def count_pending_tasks(
    session: Session, *, tenant_id: str | None, user_id: int,
    assignment: str = "all", include_candidates: bool = True,
) -> int:
    """Home-stats support ("tasks waiting on me"). NOT a len() wrapper
    around list_pending_tasks_for_super_admin -- that function returns
    every pending task for every user system-wide (no user_id param at
    all), which is the wrong shape for a "waiting on ME" stat. This
    duplicates GetPendingTasksQuery's own assignment-exists-subquery
    filter (m8flow_core services/tasks.py get_pending_tasks) directly,
    just with the tenant_id condition made optional (both on the outer
    query and inside the exists-subquery) so tenant_id=None still means
    "all tenants" while staying scoped to this one user_id.
    tenant_id=None is caller-verified-super-admin-only, same as the
    process-instance stats above. Excludes tasks on suspended instances.
    """
    stmt = (
        select(func.count())
        .select_from(WorkItemModel)
        .join(ProcessInstanceModel, ProcessInstanceModel.id == WorkItemModel.process_instance_id)
        .where(
            WorkItemModel.completed.is_(False),
            ProcessInstanceModel.status != ProcessInstanceStatus.suspended.value,
        )
    )
    exists_clause = select(1).where(
        WorkItemUserModel.work_item_id == WorkItemModel.id,
        WorkItemUserModel.user_id == user_id,
    )
    if tenant_id is not None:
        stmt = stmt.where(WorkItemModel.m8f_tenant_id == tenant_id)
        exists_clause = exists_clause.where(WorkItemUserModel.m8f_tenant_id == tenant_id)
    stmt = stmt.where(_task_inbox_filter(user_id, exists_clause, assignment, include_candidates))
    return int(session.scalar(stmt) or 0)


def run_due(
    session: Session,
    *,
    now: datetime | None = None,
    limit: int = 100,
    worker_id: str = "inline",
    tenant_id: str | None = None,
) -> int:
    """Poll due scheduler jobs and durable signal deliveries for an explicit tenant.

    Reserve one slot for signals so a busy scheduler cannot starve them. A
    positive limit of one allows one item from each queue (at most two total).
    With no explicit tenant, only scheduler jobs run and the limit is unchanged.
    """
    return _run_due_bounded(
        session, now=now, limit=2 if tenant_id is not None and limit == 1 else limit,
        worker_id=worker_id, tenant_id=tenant_id,
        queue_limit=1 if limit == 1 else None,
    )


def _run_due_bounded(
    session: Session,
    *,
    now: datetime | None = None,
    limit: int = 100,
    worker_id: str = "inline",
    tenant_id: str | None = None,
    queue_limit: int | None = None,
) -> int:
    """Drain both queues within the caller's remaining aggregate budget.

    ``queue_limit`` caps each queue separately for a public singleton poll.
    A final single remaining slot goes to signals first, then scheduler jobs
    if no signal is ready. It must not expand the caller's aggregate budget.

    The single-process timer-start, intermediate-timer, and
    process-retry job paths handled here call into m8flow_core
    (services/workflow_runtime.py) with autonomous_failure_state_persistence
    enabled: on a ServiceTaskExecutionError, core opens its own
    `autonomous_session = Session(bind=engine, ...)` bound to the same
    engine as the session passed in here and commits the process instance's
    error/recovery state on that independent session, regardless of what
    happens to `session` afterward. CompleteTaskCommand does not use this
    mechanism. Callers of run_due don't need extra commit/session handling
    for that recovery state. Compensation failures use the current transaction
    and commit only when core marks the recovery state as flushed.
    Collaboration message delivery rolls back failed attempts inside the caller's
    transaction and keeps the message retryable.
    """
    from m8flow_backend.catalog import versions

    if tenant_id is not None:
        if session.get_bind().dialect.name == "postgresql":
            versions.lock_tenant(session, tenant_id)
        _retire_stale_timer_starts(session, tenant_id)
    try:
        if limit <= 0:
            # Preserve core's validation and the host's existing error mapping.
            return api.run_due_scheduler_jobs(
                session, now=now, limit=limit, worker_id=worker_id, tenant_id=tenant_id,
            )
        scheduler_limit = limit if tenant_id is None else limit - 1
        if queue_limit is not None:
            scheduler_limit = min(scheduler_limit, queue_limit)
        scheduler_processed = 0
        if scheduler_limit > 0:
            scheduler_processed = api.run_due_scheduler_jobs(
                session, now=now, limit=scheduler_limit, worker_id=worker_id, tenant_id=tenant_id,
            )
        processed = scheduler_processed
        # Core's timer/message scheduler does not drain the signal registry.
        # The caller commits workflow advancement and consumption together.
        if tenant_id is not None and processed < limit:
            signal_limit = limit - processed
            if queue_limit is not None:
                signal_limit = min(signal_limit, queue_limit)
            processed += len(api.execute_command(
                session,
                api.RunSignalDeliveriesCommand(
                    tenant_id=tenant_id, now=now, limit=signal_limit,
                    call_activity_resolver=_call_activity_resolver(session, record_resolved_releases=True),
                ),
            ))
        # Reuse the signal reservation when it was not needed, but do not
        # repoll a scheduler queue that already returned an underfilled batch.
        scheduler_remaining = limit - processed
        if queue_limit is not None:
            scheduler_remaining = min(scheduler_remaining, queue_limit - scheduler_processed)
        if scheduler_remaining > 0 and scheduler_processed == scheduler_limit:
            processed += api.run_due_scheduler_jobs(
                session, now=now, limit=scheduler_remaining, worker_id=worker_id, tenant_id=tenant_id,
            )
        return processed
    except BpmnCoreError as exc:
        raise _map_execution_error(session, exc) from exc


def _retire_stale_timer_starts(session: Session, tenant_id: str) -> None:
    from m8flow_backend import catalog
    from m8flow_backend.catalog import versions
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    states = {model.model_id: model for model in versions.states(session, tenant_id)}
    rows = session.execute(
        select(SchedulerJobModel, BpmnProcessDefinitionModel)
        .join(BpmnProcessDefinitionModel, BpmnProcessDefinitionModel.id == SchedulerJobModel.bpmn_process_definition_id)
        .where(
            SchedulerJobModel.m8f_tenant_id == tenant_id,
            SchedulerJobModel.job_type.in_(_TIMER_START_JOB_TYPES),
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
        )
    )
    for job, definition in rows:
        model_id = definition.process_model_identifier
        model = states.get(model_id)
        if model is None:
            active = catalog.process_model_status(tenant_id=tenant_id, process_model_identifier=model_id) == "published"
        else:
            active = not model.deleted and model.status == "published" and (
                (definition.bpmn_version_control_type == "m8flow_release"
                 and definition.bpmn_version_control_identifier == f"{model.generation}:{model.latest_version}")
                or _matches_imported_baseline(session, model, definition)
            )
        if not active:
            session.delete(job)
    session.flush()


def _matches_imported_baseline(session: Session, model, definition) -> bool:
    from m8flow_backend.catalog import versioned, versions

    if model.latest_version != 1 or definition.bpmn_version_control_type == "m8flow_release":
        return False
    entry = versions.release(session, model, 1)
    if entry is None or entry.published_at is not None:
        return False
    for name in versions.bpmn_names(entry.contents):
        try:
            xml = versioned.bpmn_xml(entry.contents, name)
            if _same_definition_sources(definition, xml, versioned.dmn_xml(entry.contents, xml)):
                return True
        except ApiError:
            continue
    return False


class _StartImportPolicy:
    """Lets Start record the BPMN it runs, as the pre-next-gen host did for any
    user allowed to start: grants `process_definition.import` and nothing else,
    only inside `_definition_id_for_start`. The XML is the server's own spec
    file, never request input, and the instance creation that follows still runs
    the caller's own start check. Everything else goes to the host policy.
    """

    def authorize(self, session: Session, request: api.AuthorizationRequest) -> api.AuthorizationDecision:
        if request.command_key == api.PROCESS_DEFINITION_IMPORT_COMMAND:
            return api.AuthorizationDecision(allowed=True, reason="start_records_bpmn")
        from m8flow_backend.authorization import HostAuthorizationPolicy

        return HostAuthorizationPolicy().authorize(session, request)


def _validate_collaboration_start(
    xml: str, *,
    bpmn_process_id: str | None = None,
    collaboration_correlation_key: str | None = None,
) -> bool:
    """Validate the BPMN actually being started before importing a definition."""
    from m8flow_backend import catalog

    participants = catalog.collaboration_participants(xml, strict=True)
    if participants is not None:
        if not hasattr(api.InitializeProcessInstanceFromDefinitionCommand, "collaboration_correlation_key"):
            raise ApiError(
                "collaboration_core_upgrade_required",
                "This collaboration requires a version of m8flow-core with collaboration support.",
                409,
            )
        if bpmn_process_id is None:
            raise ApiError("collaboration_participant_required", "Choose a BPMN participant to start.", 400)
        selected = next((participant for participant in participants if participant["id"] == bpmn_process_id), None)
        if selected is None:
            raise ApiError("collaboration_participant_not_found", "BPMN participant not found.", 404)
        if not selected["startable"]:
            raise ApiError(
                "collaboration_participant_not_startable",
                "This BPMN participant starts through a modeled event.",
                409,
            )
    elif collaboration_correlation_key is not None:
        raise ApiError("validation_error", "A correlation key requires a BPMN collaboration.", 400)
    elif bpmn_process_id is not None:
        raise ApiError("validation_error", "A participant ID requires a BPMN collaboration.", 400)
    return participants is not None


def _require_manual_start(xml: str, *, bpmn_process_id: str | None = None) -> None:
    from m8flow_backend.catalog.versions import manual_start_available

    if not manual_start_available(xml, bpmn_process_id=bpmn_process_id):
        raise ApiError("process_model_signal_start_required", "This process starts through a modeled signal.", 409)


def _definition_id_for_start(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    process_model_identifier: str,
    bpmn_process_id: str | None = None,
    collaboration_correlation_key: str | None = None,
) -> int:
    """The definition Start runs: the model's primary BPMN, and the DMN it calls,
    as they are on disk.

    The catalog lists models and reads their status from the spec dir, so Start
    must run that same file -- as the pre-next-gen host did, recording the BPMN
    version as part of creating the instance. Resolving from the database alone
    broke Start whenever the two diverged: a clean rebuild (`down -v`) wipes the
    database but keeps the bind-mounted spec dir, and a definition
    stored with a DMN other than the one the BPMN calls failed "No DMN Diagram
    available".

    Imports only when this model has not yet been imported with this exact XML:
    import re-syncs timer-start jobs, so importing on every Start would keep
    rescheduling them. Definitions are unique per (tenant, XML hash) and name
    the model imported last, so a copy with identical XML is re-pointed here
    rather than reused, or the instance would be created as the other model.
    """
    from m8flow_backend import catalog
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    found = catalog.read_primary_bpmn(
        tenant_id=tenant_id, process_model_identifier=process_model_identifier
    )
    if found is None:
        raise ApiError(
            "not_found", f"No BPMN file for process model {process_model_identifier}", 404
        )
    file_name, xml = found
    _validate_collaboration_start(
        xml, bpmn_process_id=bpmn_process_id,
        collaboration_correlation_key=collaboration_correlation_key,
    )
    _require_manual_start(xml)
    dmn_xml = catalog.model_dmn_xml(
        tenant_id=tenant_id, process_model_identifier=process_model_identifier, bpmn_xml=xml
    )
    # Core keys definitions by the canonical process XML digest.
    xml_hash = hashlib.sha256(xml.encode("utf-8")).hexdigest()

    def imported_as_this_model() -> BpmnProcessDefinitionModel | None:
        # one_or_none: (tenant, hash) is unique in core, so there is no row to pick
        # between. populate_existing: re-read after waiting on the lock below.
        definition = session.scalars(
            select(BpmnProcessDefinitionModel)
            .where(
                BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
                BpmnProcessDefinitionModel.process_xml_digest == xml_hash,
            )
            .execution_options(populate_existing=True)
        ).one_or_none()
        if (
            definition is not None
            and definition.process_model_identifier == process_model_identifier
            # Core keeps the stored DMN when given None, so only a different one re-imports.
            and (dmn_xml is None or definition.source_dmn_xml == dmn_xml)
        ):
            return definition
        return None

    definition = imported_as_this_model()
    if definition is not None:
        return definition.id
    if session.get_bind().dialect.name == "postgresql":
        # Two first Starts of this XML would both insert it and the loser would
        # fail on the (tenant, hash) unique key. Serialize them: the commit below
        # releases the lock and the loser then finds the winner's import.
        # SQLite already serializes writers. 64-bit key (not 32-bit `hashtext`)
        # so unrelated imports practically never wait on each other; signed to
        # fit bigint, so negative keys are expected.
        key = hashlib.sha256(f"m8flow:start-import:{tenant_id}:{xml_hash}".encode()).digest()
        session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int.from_bytes(key[:8], "big", signed=True)},
        )
        definition = imported_as_this_model()
    if definition is None:
        with api.authorization_policy_scope(_StartImportPolicy()):
            definition = import_definition(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                bpmn_identifier=process_model_identifier,
                source_bpmn_xml=xml,
                source_dmn_xml=dmn_xml,
                bpmn_name=file_name,
            )
    # Committed for the same reason as identity._write_tenant_field_3: core
    # prepares the instance in an independent session that records the BPMN
    # version snapshot too, and against this import still uncommitted it waits on
    # our row forever (PostgreSQL) or fails "database is locked" (SQLite). The
    # import stands on its own -- it is the model as published on disk.
    session.commit()
    return definition.id


# `process_instance_metadata.value` is a bounded varchar in core. Read the width from the
# model so it cannot drift.
_METADATA_VALUE_MAX_LENGTH = (
    getattr(ProcessInstanceMetadataModel.__table__.c.value.type, "length", None) or 255
)


def start_variables(variables: Any) -> dict[str, str] | None:
    """Start variables as the metadata text core reads back with their types.

    Strings are stored as quoted literals, so ``"123"`` stays a string instead of
    becoming the integer 123; numbers and booleans use their JSON text, which
    core reads as the matching Python value. Values whose stored text
    would not fit the metadata column are rejected rather than cut, since a cut
    value could change a start condition's result. For the HTTP start routes'
    ``variables``; other callers pass their own metadata to ``start``.
    """
    if variables is None:
        return None
    if (
        not isinstance(variables, dict)
        or len(variables) > 50
        or not all(
            isinstance(key, str) and key.isidentifier() and not keyword.iskeyword(key)
            for key in variables
        )
    ):
        raise ApiError("validation_error", "variables must be an object of at most 50 variable names", 400)
    encoded: dict[str, str] = {}
    for key, value in variables.items():
        if isinstance(value, str):
            text = repr(value)
        elif isinstance(value, (bool, int, float)):
            text = json.dumps(value)
        else:
            raise ApiError("validation_error", f"variables.{key} must be a string, number or boolean", 400)
        if len(text) > _METADATA_VALUE_MAX_LENGTH:
            raise ApiError(
                "validation_error",
                f"variables.{key} is too long; stored values are limited to {_METADATA_VALUE_MAX_LENGTH} characters",
                400,
            )
        encoded[key] = text
    return encoded


def _stringify_metadata_value(value: Any) -> str:
    """One task-payload value as instance metadata, truncated to fit the column.

    Core reads these rows back with ``ast.literal_eval`` and applies them as task
    data, so dicts and lists are stored as Python literals: JSON's
    ``true``/``false``/``null`` do not parse and the value would come back as a str.

    Unbounded, a single long form field (or a large dict/list) fails the INSERT and
    takes the whole task completion down with it -- PostgreSQL raises
    StringDataRightTruncation rather than silently trimming.
    """
    if isinstance(value, str):
        text = value
    elif isinstance(value, (dict, list)):
        text = repr(value)
    else:
        text = json.dumps(value)
    return text[:_METADATA_VALUE_MAX_LENGTH]
