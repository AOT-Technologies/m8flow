# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""One-time reconciliation for published timer-start models after core upgrades."""

from __future__ import annotations

from dataclasses import dataclass, field
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as SafeElementTree
from flask import g, has_app_context
from m8flow_core import api
from m8flow_core.models.user import UserModel
from m8flow_core.services.tenant_users import (
    tenant_identifiers_for,
    user_belongs_to_tenant,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from m8flow_backend import catalog, workflow
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus


@dataclass
class TimerStartReconciliationResult:
    candidates: list[str] = field(default_factory=list)
    reconciled: list[str] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)


class _TimerStartBackfillImportPolicy:
    """Authorize only the internal import needed for one backfill model."""

    def __init__(self, *, tenant_id: str, model_id: str) -> None:
        self.tenant_id = tenant_id
        self.model_id = model_id

    def authorize(
        self, session: Session, request: api.AuthorizationRequest
    ) -> api.AuthorizationDecision:
        del session
        if (
            request.command_key == api.PROCESS_DEFINITION_IMPORT_COMMAND
            and request.tenant_id == self.tenant_id
            and request.resource_type == "process_definition"
            and request.resource_id == self.model_id
        ):
            return api.AuthorizationDecision(
                allowed=True, reason="timer_start_backfill"
            )
        return api.AuthorizationDecision(
            allowed=False, reason="outside_timer_start_backfill_scope"
        )


def _local_name(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _has_executable_timer_start(bpmn_xml: str) -> bool:
    """Only select timer start events belonging to executable BPMN processes."""
    try:
        root = SafeElementTree.fromstring(bpmn_xml)
    except (ParseError, ValueError):
        return False

    for process in (
        element for element in root if _local_name(element.tag) == "process"
    ):
        if process.get("isExecutable", "false").strip().lower() not in {"true", "1"}:
            continue
        for start in (
            element for element in process if _local_name(element.tag) == "startEvent"
        ):
            if any(_local_name(child.tag) == "timerEventDefinition" for child in start):
                return True
    return False


def find_published_timer_start_models(
    session: Session,
    *,
    tenant_id: str,
    failures: dict[str, str] | None = None,
) -> list[str]:
    """Return published models in one tenant whose primary BPMN has a timer start."""
    if not has_app_context():
        raise RuntimeError(
            "Timer-start catalog reconciliation requires a Flask app context"
        )

    # Catalog helpers read versioned working copies from the current app-context
    # session. Keep this maintenance session explicit and restore any prior binding.
    previous_session = getattr(g, "db_session", None)
    previous_ownership = getattr(g, "m8flow_owns_db_session", False)
    g.db_session = session
    g.m8flow_owns_db_session = False
    try:
        if session.get(M8flowTenantModel, tenant_id) is None:
            raise ValueError(f"Unknown tenant ID: {tenant_id}")
        candidates: list[str] = []
        for model_id in catalog.list_models(tenant_id=tenant_id, session=session):
            try:
                if (
                    catalog.process_model_status(
                        tenant_id=tenant_id,
                        process_model_identifier=model_id,
                    )
                    != catalog.PROCESS_MODEL_STATUS_PUBLISHED
                ):
                    continue
                files = catalog.list_model_files(
                    tenant_id=tenant_id,
                    process_model_identifier=model_id,
                )
                primary_name = next(
                    (
                        row["name"]
                        for row in files
                        if row.get("primary")
                        and str(row.get("name", "")).lower().endswith(".bpmn")
                    ),
                    None,
                )
                if primary_name is None:
                    primary_name = next(
                        (
                            row["name"]
                            for row in files
                            if str(row.get("name", "")).lower().endswith(".bpmn")
                        ),
                        None,
                    )
                if primary_name is None:
                    continue
                primary_bpmn = catalog.read_model_file(
                    tenant_id=tenant_id,
                    process_model_identifier=model_id,
                    file_name=primary_name,
                )
                if primary_bpmn is None:
                    continue
                if _has_executable_timer_start(primary_bpmn.decode("utf-8")):
                    candidates.append(model_id)
            except Exception as exc:
                if failures is None:
                    raise
                failures[model_id] = str(exc)
        return candidates
    finally:
        g.db_session = previous_session
        g.m8flow_owns_db_session = previous_ownership


def reconcile_published_timer_start_models(
    session: Session,
    *,
    tenant_id: str,
    user_id: int,
    apply: bool,
) -> TimerStartReconciliationResult:
    """Find and optionally reconcile published timer models for exactly one tenant.

    Applying uses the normal core import command and authorization policy. The
    tenant lock and source/job checks in ``reconcile_process_model_timer_starts``
    make reruns safe: matching active jobs keep their IDs and next-fire times;
    only missing/stale schedules are replaced.
    """
    result = TimerStartReconciliationResult()
    result.candidates = find_published_timer_start_models(
        session,
        tenant_id=tenant_id,
        failures=result.failures,
    )
    if not apply:
        return result

    previous_session = getattr(g, "db_session", None)
    previous_ownership = getattr(g, "m8flow_owns_db_session", False)
    g.db_session = session
    g.m8flow_owns_db_session = False
    try:
        for model_id in result.candidates:
            try:
                workflow.reconcile_process_model_timer_starts(
                    session,
                    tenant_id=tenant_id,
                    process_model_identifier=model_id,
                    status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
                    user_id=user_id,
                )
                session.commit()
                result.reconciled.append(model_id)
            except Exception as exc:
                session.rollback()
                result.failures[model_id] = str(exc)
    finally:
        g.db_session = previous_session
        g.m8flow_owns_db_session = previous_ownership
    return result


def backfill_active_tenants_timer_start_models(
    session: Session,
) -> TimerStartReconciliationResult:
    """Restore missing schedules for all active tenants during backend startup.

    Core requires a tenant member as the import actor. The internal policy is
    scoped to the exact tenant/model import performed here; it does not alter
    authorization for API requests or any other core command. If no local
    member exists, report the tenant and retry on a later backend startup.
    """
    if not has_app_context():
        raise RuntimeError("Timer-start startup backfill requires a Flask app context")

    result = TimerStartReconciliationResult()
    tenants = session.scalars(
        select(M8flowTenantModel)
        .where(M8flowTenantModel.status == TenantStatus.ACTIVE)
        .order_by(M8flowTenantModel.id)
    ).all()
    for tenant in tenants:
        tenant_id = tenant.id
        tenant_failures: dict[str, str] = {}
        try:
            model_ids = find_published_timer_start_models(
                session,
                tenant_id=tenant_id,
                failures=tenant_failures,
            )
        except Exception as exc:
            result.failures[tenant_id] = str(exc)
            session.rollback()
            continue

        if tenant_failures:
            session.rollback()
        if not model_ids:
            result.failures.update(
                {
                    f"{tenant_id}/{model_id}": message
                    for model_id, message in tenant_failures.items()
                }
            )
            continue

        tenant_identifiers = tenant_identifiers_for(session, tenant_id)
        tenant_users = session.scalars(select(UserModel).order_by(UserModel.id)).all()
        actor = next(
            (
                user
                for user in tenant_users
                if user_belongs_to_tenant(user, tenant_identifiers)
            ),
            None,
        )
        for model_id in model_ids:
            key = f"{tenant_id}/{model_id}"
            result.candidates.append(key)
            if actor is None:
                result.failures[key] = (
                    "No local user belongs to this tenant; startup backfill "
                    "will retry later."
                )
                continue
            try:
                with api.authorization_policy_scope(
                    _TimerStartBackfillImportPolicy(
                        tenant_id=tenant_id, model_id=model_id
                    )
                ):
                    workflow.reconcile_process_model_timer_starts(
                        session,
                        tenant_id=tenant_id,
                        process_model_identifier=model_id,
                        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
                        user_id=actor.id,
                    )
                session.commit()
                result.reconciled.append(key)
            except Exception as exc:
                session.rollback()
                result.failures[key] = str(exc)
        result.failures.update(
            {
                f"{tenant_id}/{model_id}": message
                for model_id, message in tenant_failures.items()
            }
        )
    return result
