# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""One-time reconciliation for published timer-start models after core upgrades."""

from __future__ import annotations

from dataclasses import dataclass, field
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as SafeElementTree
from flask import g, has_app_context
from sqlalchemy.orm import Session

from m8flow_backend import catalog, workflow
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel


@dataclass
class TimerStartReconciliationResult:
    candidates: list[str] = field(default_factory=list)
    reconciled: list[str] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)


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
