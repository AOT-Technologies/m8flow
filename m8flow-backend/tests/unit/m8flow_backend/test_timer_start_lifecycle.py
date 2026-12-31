# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

from m8flow_core.models.bpmn_process_definition import (
    BpmnProcessDefinitionModel,
    PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY,
)
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.scheduler_job import SchedulerJobModel
from m8flow_core.models.task import TaskModel
from m8flow_core.models.task_definition import TaskDefinitionModel

from m8flow_backend import catalog, workflow
from m8flow_backend.catalog import versions
from m8flow_backend.auth import encode_auth_token
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
from m8flow_backend.identity import (
    ensure_membership,
    ensure_tenant,
    ensure_user,
    sync_groups,
)
from m8flow_core.services.authorization import ROLE_ADMIN, ensure_v1_role


TIMER_START_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
 targetNamespace="https://example.test/timers">
  <bpmn:process id="Process_timer_lifecycle" isExecutable="true">
    <bpmn:startEvent id="Start_timer">
      <bpmn:timerEventDefinition>
        <bpmn:timeCycle xsi:type="bpmn:tFormalExpression">'R/PT5M'</bpmn:timeCycle>
      </bpmn:timerEventDefinition>
    </bpmn:startEvent>
    <bpmn:sequenceFlow id="flow_start_task" sourceRef="Start_timer" targetRef="Task_review" />
    <bpmn:userTask id="Task_review" name="Review timer occurrence" />
    <bpmn:sequenceFlow id="flow_task_end" sourceRef="Task_review" targetRef="End_event" />
    <bpmn:endEvent id="End_event" />
  </bpmn:process>
</bpmn:definitions>
"""
PLAIN_START_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_plain_start" isExecutable="true">
    <bpmn:startEvent id="Start_manual" />
    <bpmn:sequenceFlow id="flow_start_end" sourceRef="Start_manual" targetRef="End_event" />
    <bpmn:endEvent id="End_event" />
  </bpmn:process>
</bpmn:definitions>
"""
FAILING_TIMER_START_BPMN = TIMER_START_BPMN.replace(
    '<bpmn:userTask id="Task_review" name="Review timer occurrence" />',
    '''<bpmn:scriptTask id="Task_review" name="Failing timer script">
      <bpmn:script>raise Exception("scheduled script failed")</bpmn:script>
    </bpmn:scriptTask>''',
)


def _seed_model(
    session,
    monkeypatch,
    tmp_path,
    *,
    tenant_id: str,
    model_id: str,
    bpmn: str = TIMER_START_BPMN,
):
    monkeypatch.setenv(
        "M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs")
    )
    tenant = ensure_tenant(session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        session,
        username=f"timer-admin-{tenant_id}",
        service="https://example.test/realms/m8flow",
        service_id=f"timer-admin-{tenant_id}",
        email=f"timer-admin-{tenant_id}@example.test",
    )
    ensure_membership(session, user, tenant)
    ensure_v1_role(
        session,
        tenant_id=tenant_id,
        role_name=ROLE_ADMIN,
        user_ids=[user.id],
    )
    catalog.add_process_model(
        {
            "id": model_id,
            "display_name": "Timer lifecycle",
            "status": catalog.PROCESS_MODEL_STATUS_DRAFT,
            "primary_file_name": "timer.bpmn",
        },
        tenant_id=tenant_id,
    )
    catalog.write_spec_file(
        tenant_id=tenant_id,
        path=model_id,
        file_name="timer.bpmn",
        content=bpmn.encode("utf-8"),
    )
    catalog.save(
        session,
        path=model_id,
        xml=bpmn,
        tenant_id=tenant_id,
        user_id=user.id,
    )
    return user


def _timer_jobs(session, tenant_id: str, model_id: str):
    definition_ids = sa.select(BpmnProcessDefinitionModel.id).where(
        BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
        BpmnProcessDefinitionModel.properties_json[
            PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
        ].as_string()
        == model_id,
    )
    return list(
        session.scalars(
            sa.select(SchedulerJobModel)
            .where(
                SchedulerJobModel.m8f_tenant_id == tenant_id,
                SchedulerJobModel.bpmn_process_definition_id.in_(definition_ids),
                SchedulerJobModel.job_type.in_(("timer_start", "timer_start_occurrence")),
            )
            .order_by(SchedulerJobModel.job_type, SchedulerJobModel.run_at)
        ).all()
    )


def _instance_task_ids(session, tenant_id: str, instance_id: int) -> set[str]:
    return set(
        session.scalars(
            sa.select(TaskDefinitionModel.bpmn_identifier)
            .join(TaskModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
            .where(
                TaskModel.process_instance_id == instance_id,
                TaskModel.m8f_tenant_id == tenant_id,
            )
        ).all()
    )


def test_catalog_save_acquires_tenant_lock_once_before_import(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-lock-contract-tenant"
    lock_and_import_order = []
    original_lock = versions.lock_tenant
    original_import = workflow.import_definition

    def record_lock(session, requested_tenant_id):
        lock_and_import_order.append(("lock", requested_tenant_id))
        return original_lock(session, requested_tenant_id)

    def record_import(*args, **kwargs):
        lock_and_import_order.append(("import", kwargs["tenant_id"]))
        return original_import(*args, **kwargs)

    monkeypatch.setattr(versions, "lock_tenant", record_lock)
    monkeypatch.setattr(workflow, "import_definition", record_import)
    _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id="timers/lock-contract",
    )

    assert lock_and_import_order == [("lock", tenant_id), ("import", tenant_id)]


def test_first_catalog_save_creates_model_when_model_directory_is_missing(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-first-save-tenant"
    model_id = "timers/first-save"
    monkeypatch.setenv(
        "M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs")
    )
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username="timer-first-save-admin",
        service="https://example.test/realms/m8flow",
        service_id="timer-first-save-admin",
    )
    ensure_membership(db_session, user, tenant)
    ensure_v1_role(
        db_session,
        tenant_id=tenant_id,
        role_name=ROLE_ADMIN,
        user_ids=[user.id],
    )
    model_dir = tmp_path / "specs" / tenant_id / model_id
    assert not model_dir.exists()

    catalog.save(
        db_session,
        path=model_id,
        xml=TIMER_START_BPMN,
        tenant_id=tenant_id,
        user_id=user.id,
    )

    assert (model_dir / "first-save.bpmn").read_text(encoding="utf-8") == TIMER_START_BPMN


def test_saving_secondary_bpmn_preserves_primary_timer_start_schedule(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-secondary-file-tenant"
    model_id = "timers/secondary-file"
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
    )

    published = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=published["status"],
        user_id=user.id,
    )
    primary_job = next(
        job for job in _timer_jobs(db_session, tenant_id, model_id)
        if job.job_type == "timer_start"
    )
    primary_job_id = primary_job.id
    primary_run_at = primary_job.run_at

    secondary_bpmn = TIMER_START_BPMN.replace(
        "Process_timer_lifecycle", "Process_secondary_timer"
    )
    catalog.save(
        db_session,
        path=model_id,
        file_name="secondary.bpmn",
        xml=secondary_bpmn,
        tenant_id=tenant_id,
        user_id=user.id,
    )

    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(jobs) == 1
    assert jobs[0].id == primary_job_id
    assert jobs[0].run_at == primary_run_at


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect()])
def test_timer_start_model_identifier_json_filter_compiles_for_supported_dialects(dialect):
    """The JSON text filter used by reconcile/list queries must compile on SQLite and PG."""
    expression = (
        BpmnProcessDefinitionModel.properties_json[
            PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
        ].as_string()
        == "timers/recurring"
    )
    statement = sa.select(BpmnProcessDefinitionModel.id).where(expression)

    compiled = statement.compile(dialect=dialect)
    assert "bpmn_process_definition" in str(compiled)
    assert "timers/recurring" in compiled.params.values()


def _poll_twice(session, *, tenant_id: str) -> None:
    now = datetime.now(timezone.utc)
    assert workflow.run_due(
        session,
        now=now,
        worker_id="timer-lifecycle-test",
        tenant_id=tenant_id,
    ) == 1
    session.flush()
    assert workflow.run_due(
        session,
        now=now + timedelta(seconds=1),
        worker_id="timer-lifecycle-test",
        tenant_id=tenant_id,
    ) == 1
    session.flush()


def _poll_celery_twice(expected_jobs: int = 1) -> None:
    from m8flow_backend.scheduler import poll_due_task

    assert poll_due_task.apply().get() == expected_jobs
    # Core may persist a separate immediately-due occurrence job after
    # processing the recurring schedule. Assert resulting instances below and
    # drain any immediate follow-up work.
    assert poll_due_task.apply().get() in (0, expected_jobs)
    assert poll_due_task.apply().get() == 0


def test_timer_start_lifecycle_publishes_recurring_independent_instances_and_pauses(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-lifecycle-tenant"
    model_id = "timers/recurring"
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
    )

    # A draft definition must not retain the timer job that core creates while
    # importing BPMN. No manual workflow.start() call is made in this test.
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    assert db_session.scalars(
        sa.select(ProcessInstanceModel.id).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id
        )
    ).all() == []

    identity = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=identity["status"],
        user_id=user.id,
    )
    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in jobs] == ["timer_start"]
    # This query uses the same JSON `.as_string()` filter against SQLite that
    # production uses against PostgreSQL; assert the API metadata query sees
    # only this tenant/model's active timer-start row.
    schedules = workflow.list_process_model_timer_start_schedules(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
    )
    assert len(schedules) == 1
    assert schedules[0]["next_run_at"] == jobs[0].run_at.isoformat()

    # Repeating the same publish reconciliation must reuse the active
    # definition and preserve its scheduled fire time instead of importing a
    # second definition and resetting the recurring timer.
    active_job_id = jobs[0].id
    active_run_at = jobs[0].run_at
    definition_count = db_session.scalar(
        sa.select(sa.func.count(BpmnProcessDefinitionModel.id)).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.properties_json[
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
            ].as_string()
            == model_id,
        )
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=identity["status"],
        user_id=user.id,
    )
    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(jobs) == 1
    assert jobs[0].id == active_job_id
    assert jobs[0].run_at == active_run_at
    assert db_session.scalar(
        sa.select(sa.func.count(BpmnProcessDefinitionModel.id)).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.properties_json[
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
            ].as_string()
            == model_id,
        )
    ) == definition_count

    now = datetime.now(timezone.utc)
    jobs[0].run_at = now - timedelta(seconds=1)
    db_session.commit()
    _poll_twice(db_session, tenant_id=tenant_id)
    first_id = db_session.scalar(
        sa.select(ProcessInstanceModel.id).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id
        )
    )
    assert first_id is not None
    assert db_session.get(ProcessInstanceModel, first_id).status == "user_input_required"

    # The first instance remains waiting on its user task while a later cycle
    # occurrence creates a separate process instance.
    recurring = next(job for job in _timer_jobs(db_session, tenant_id, model_id) if job.job_type == "timer_start")
    recurring.run_at = now - timedelta(seconds=1)
    db_session.commit()
    _poll_twice(db_session, tenant_id=tenant_id)
    instance_ids = db_session.scalars(
        sa.select(ProcessInstanceModel.id)
        .where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
        .order_by(ProcessInstanceModel.id)
    ).all()
    assert len(instance_ids) == 2
    assert all(db_session.get(ProcessInstanceModel, instance_id).status == "user_input_required" for instance_id in instance_ids)
    assert workflow.run_due(
        db_session,
        now=now + timedelta(seconds=5),
        worker_id="timer-lifecycle-test",
        tenant_id=tenant_id,
    ) == 0

    # Pause after the schedule row has created an occurrence but before that
    # occurrence starts a process. Both kinds of pending timer-start work must
    # be removed by the lifecycle transition.
    recurring = next(
        job for job in _timer_jobs(db_session, tenant_id, model_id) if job.job_type == "timer_start"
    )
    recurring.run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    assert workflow.run_due(
        db_session,
        now=datetime.now(timezone.utc),
        worker_id="timer-lifecycle-test",
        tenant_id=tenant_id,
    ) == 1
    assert {job.job_type for job in _timer_jobs(db_session, tenant_id, model_id)} == {
        "timer_start",
        "timer_start_occurrence",
    }

    paused = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PAUSED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=paused["status"],
        user_id=user.id,
    )
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    db_session.commit()

    republished = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=republished["status"],
        user_id=user.id,
    )
    db_session.commit()
    assert [job.job_type for job in _timer_jobs(db_session, tenant_id, model_id)] == [
        "timer_start"
    ]


def test_sample_with_manual_and_timer_starts_schedules_and_keeps_paths_independent(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-manual-start-tenant"
    model_id = "timers/manual-and-timer"
    sample_path = (
        Path(__file__).parents[2]
        / "fixtures"
        / "timer_start"
        / "row05-timer-plus-manual-start.bpmn"
    )
    sample_bpmn = sample_path.read_text(encoding="utf-8")
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=sample_bpmn,
    )

    # Importing the draft must not schedule it. Publishing should activate the
    # timer even though the same process also has a plain start event.
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    published = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=published["status"],
        user_id=user.id,
    )
    schedule = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in schedule] == ["timer_start"]
    initial_job_id = schedule[0].id
    initial_run_at = schedule[0].run_at
    assert len(
        workflow.list_process_model_timer_start_schedules(
            db_session,
            tenant_id=tenant_id,
            process_model_identifier=model_id,
        )
    ) == 1

    # A direct/manual start must take the manual branch and leave the timer's
    # identity and next-fire time untouched.
    manual_instance = workflow.start(
        db_session,
        tenant_id=tenant_id,
        user_id=user.id,
        process_model_identifier=model_id,
    )
    manual_task_ids = _instance_task_ids(db_session, tenant_id, manual_instance.id)
    assert "Task_manual" in manual_task_ids
    assert "Task_timer" not in manual_task_ids
    schedule_after_manual_start = _timer_jobs(db_session, tenant_id, model_id)
    assert len(schedule_after_manual_start) == 1
    assert schedule_after_manual_start[0].id == initial_job_id
    assert schedule_after_manual_start[0].run_at == initial_run_at

    # Drive all three R3/PT2M occurrences without waiting. Each scheduled
    # instance must use the timer branch, and the manual instance remains a
    # separate fourth instance.
    timer_instance_ids: list[int] = []
    recurring_job = schedule_after_manual_start[0]
    now = datetime.now(timezone.utc)
    for _ in range(3):
        recurring_job.run_at = now - timedelta(seconds=1)
        db_session.commit()
        _poll_twice(db_session, tenant_id=tenant_id)

        current_ids = set(
            db_session.scalars(
                sa.select(ProcessInstanceModel.id).where(
                    ProcessInstanceModel.m8f_tenant_id == tenant_id
                )
            ).all()
        )
        new_ids = current_ids - {manual_instance.id, *timer_instance_ids}
        assert len(new_ids) == 1
        timer_instance_id = new_ids.pop()
        timer_instance_ids.append(timer_instance_id)
        timer_task_ids = _instance_task_ids(db_session, tenant_id, timer_instance_id)
        assert "Task_timer" in timer_task_ids
        assert "Task_manual" not in timer_task_ids

        remaining_schedule = _timer_jobs(db_session, tenant_id, model_id)
        if len(timer_instance_ids) < 3:
            assert len(remaining_schedule) == 1
            assert remaining_schedule[0].id == initial_job_id
        else:
            assert remaining_schedule == []

    assert len(
        db_session.scalars(
            sa.select(ProcessInstanceModel.id).where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id
            )
        ).all()
    ) == 4


def test_process_model_api_publication_reconciles_timer_start_jobs(
    client, db_session, monkeypatch, tmp_path
):
    """Exercise the catalog lifecycle through the same API used by the designer."""
    tenant_id = "timer-api-lifecycle-tenant"
    model_id = "timers/api-published"
    sample_bpmn = (
        Path(__file__).parents[2]
        / "fixtures"
        / "timer_start"
        / "row05-timer-plus-manual-start.bpmn"
    ).read_text(encoding="utf-8")
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=sample_bpmn,
    )
    user = ensure_user(
        db_session,
        username=f"timer-api-editor-{tenant_id}",
        service="https://example.test/realms/m8flow",
        service_id=f"timer-api-editor-{tenant_id}",
    )
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    ensure_membership(db_session, user, tenant)
    sync_groups(
        db_session,
        user=user,
        group_identifiers=[f"{tenant_id}:editor"],
        tenant_id=tenant_id,
    )
    from m8flow_core.services.authorization import ensure_v1_role as ensure_core_v1_role

    ensure_core_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    # The ASGI request and Celery task each open their own SQLAlchemy session.
    # Commit fixture setup before invoking them to avoid holding SQLite's write
    # lock from the test session while the request authenticates.
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    headers = {"Authorization": f"Bearer {encode_auth_token(user=user)}"}
    model_url = "/v1.0/m8flow/process-models/timers:api-published"

    # Draft has no timer jobs. Publishing through the API imports/synchronizes
    # the model's current primary BPMN. The test then checks both the scheduled
    # path and the ordinary manual-start endpoint against that published model.
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    published = client.put(model_url, headers=headers, json={"status": "published"})
    assert published.status_code == 200, published.get_json()
    jobs_before_start = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in jobs_before_start] == ["timer_start"]
    recurring_job_id = jobs_before_start[0].id
    recurring_run_at = jobs_before_start[0].run_at

    # Publishing a timer-start model also leaves the ordinary manual start
    # action available. It creates one independent instance without consuming
    # or duplicating the recurring scheduler record.
    start_url = f"{model_url}/start"
    manual_start = client.post(start_url, headers=headers)
    assert manual_start.status_code == 201, manual_start.get_json()
    manual_instance_id = manual_start.get_json()["id"]
    manual_task_ids = _instance_task_ids(db_session, tenant_id, manual_instance_id)
    assert "Task_manual" in manual_task_ids
    assert "Task_timer" not in manual_task_ids

    # Verify the persisted row after the request's independent session commits.
    # A query through db_session alone can return its identity-map copy, hiding
    # an update to the schedule made by the manual-start request.
    from m8flow_backend.db import get_session_factory

    db_session.expire_all()
    with get_session_factory()() as verification_session:
        jobs_after_start = _timer_jobs(verification_session, tenant_id, model_id)
    assert len(jobs_after_start) == 1
    assert jobs_after_start[0].id == recurring_job_id
    assert jobs_after_start[0].run_at == recurring_run_at

    # Exercise three R3/PT2M occurrences through the same Celery poll task used
    # in production. Move each due time into the past so the test stays fast.
    scheduled_instance_ids: list[int] = []
    for occurrence in range(3):
        recurring_job = next(
            job
            for job in _timer_jobs(db_session, tenant_id, model_id)
            if job.job_type == "timer_start"
        )
        assert recurring_job.id == recurring_job_id
        recurring_job.run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db_session.commit()
        _poll_celery_twice()
        db_session.expire_all()

        current_instance_ids = set(
            db_session.scalars(
                sa.select(ProcessInstanceModel.id).where(
                    ProcessInstanceModel.m8f_tenant_id == tenant_id
                )
            ).all()
        )
        new_instance_ids = current_instance_ids - {
            manual_instance_id,
            *scheduled_instance_ids,
        }
        assert len(new_instance_ids) == 1
        scheduled_instance_id = new_instance_ids.pop()
        scheduled_instance_ids.append(scheduled_instance_id)
        timer_task_ids = _instance_task_ids(
            db_session, tenant_id, scheduled_instance_id
        )
        assert "Task_timer" in timer_task_ids
        assert "Task_manual" not in timer_task_ids

        remaining_jobs = _timer_jobs(db_session, tenant_id, model_id)
        if occurrence < 2:
            assert len(remaining_jobs) == 1
            assert remaining_jobs[0].id == recurring_job_id
        else:
            assert remaining_jobs == []

    assert len(scheduled_instance_ids) == 3
    assert (
        db_session.scalar(
            sa.select(sa.func.count(ProcessInstanceModel.id)).where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id
            )
        )
        == 4
    )

    # Pause after the finite schedule is exhausted, then resume to create a
    # fresh pending timer job for the cancellation assertion below.
    paused = client.put(model_url, headers=headers, json={"status": "paused"})
    assert paused.status_code == 200, paused.get_json()
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    assert client.post(start_url, headers=headers).status_code == 409

    republished = client.put(model_url, headers=headers, json={"status": "published"})
    assert republished.status_code == 200, republished.get_json()
    pending_jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in pending_jobs] == ["timer_start"]

    # Pausing while the new schedule is pending must remove the persisted job.
    with get_session_factory()() as verification_session:
        persisted_pending_jobs = _timer_jobs(verification_session, tenant_id, model_id)
    assert len(persisted_pending_jobs) == 1
    paused_with_pending_timer = client.put(
        model_url, headers=headers, json={"status": "paused"}
    )
    assert paused_with_pending_timer.status_code == 200, (
        paused_with_pending_timer.get_json()
    )
    with get_session_factory()() as verification_session:
        assert _timer_jobs(verification_session, tenant_id, model_id) == []
    assert client.post(start_url, headers=headers).status_code == 409

    resumed = client.put(model_url, headers=headers, json={"status": "published"})
    assert resumed.status_code == 200, resumed.get_json()
    resumed_jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in resumed_jobs] == ["timer_start"]
    resumed_manual_start = client.post(start_url, headers=headers)
    assert resumed_manual_start.status_code == 201, resumed_manual_start.get_json()
    db_session.expire_all()
    assert len(_timer_jobs(db_session, tenant_id, model_id)) == 1

    # Unpublishing also cancels a still-pending schedule.
    unpublished = client.put(model_url, headers=headers, json={"status": "draft"})
    assert unpublished.status_code == 200, unpublished.get_json()
    with get_session_factory()() as verification_session:
        assert _timer_jobs(verification_session, tenant_id, model_id) == []
    assert client.post(start_url, headers=headers).status_code == 409


def test_cron_timer_start_fixture_publishes_fires_and_reschedules(
    client, db_session, monkeypatch, tmp_path
):
    """The Camunda-style cron sample is publishable and recurring in the host."""
    tenant_id = "timer-cron-api-tenant"
    model_id = "timers/cron-fixture"
    fixture_path = (
        Path(__file__).parents[2]
        / "fixtures"
        / "timer_start"
        / "row06-timer-start-cron.bpmn"
    )
    sample_bpmn = fixture_path.read_text(encoding="utf-8")
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=sample_bpmn,
    )
    sync_groups(
        db_session,
        user=user,
        group_identifiers=[f"{tenant_id}:editor"],
        tenant_id=tenant_id,
    )
    from m8flow_core.services.authorization import ensure_v1_role as ensure_core_v1_role

    ensure_core_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    headers = {"Authorization": f"Bearer {encode_auth_token(user=user)}"}
    model_url = f"/v1.0/m8flow/process-models/{model_id.replace('/', ':')}"

    schedule_lower_bound = datetime.now(timezone.utc)
    published = client.put(model_url, headers=headers, json={"status": "published"})
    assert published.status_code == 200, published.get_json()

    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.job_type for job in jobs] == ["timer_start"]
    recurring_job_id = jobs[0].id
    assert jobs[0].run_at > schedule_lower_bound
    cron_event_value = jobs[0].payload_json["timer_task"]["event_value"]
    assert cron_event_value["cron"] == "0 0/5 * * * ?"
    assert cron_event_value["cycles"] == -1
    assert cron_event_value["timezone"] == "UTC"
    assert jobs[0].run_at.minute % 5 == 0
    assert jobs[0].run_at.second == 0
    schedules = workflow.list_process_model_timer_start_schedules(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
    )
    assert len(schedules) == 1
    assert schedules[0]["next_run_at"] == jobs[0].run_at.isoformat()

    # Move the cron job's persisted due time into the past so this integration
    # test exercises the production scheduler service and occurrence path
    # without waiting for the next five-minute wall-clock boundary. The direct
    # service call keeps this test independent of an external Redis worker.
    # Keep core's clock real so this also guards against the prior cron
    # occurrence catch-up loop when a start was forced due.
    jobs[0].run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    first_fire_lower_bound = datetime.now(timezone.utc)
    _poll_twice(db_session, tenant_id=tenant_id)
    db_session.expire_all()

    instance_ids = db_session.scalars(
        sa.select(ProcessInstanceModel.id).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id
        )
    ).all()
    assert len(instance_ids) == 1
    task_ids = _instance_task_ids(db_session, tenant_id, instance_ids[0])
    assert "Task_record" in task_ids
    assert "Task_Review_run" in task_ids

    # The cron schedule is unbounded. Its original scheduler row survives the
    # fire and points to a later five-minute boundary.
    recurring_jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(recurring_jobs) == 1
    assert recurring_jobs[0].job_type == "timer_start"
    assert recurring_jobs[0].id == recurring_job_id
    assert recurring_jobs[0].run_at > first_fire_lower_bound
    assert recurring_jobs[0].run_at.minute % 5 == 0
    assert recurring_jobs[0].run_at.second == 0
    next_schedules = workflow.list_process_model_timer_start_schedules(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
    )
    assert len(next_schedules) == 1
    assert next_schedules[0]["next_run_at"] == recurring_jobs[0].run_at.isoformat()

    first_next_run_at = recurring_jobs[0].run_at
    recurring_jobs[0].run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    second_fire_lower_bound = datetime.now(timezone.utc)
    _poll_twice(db_session, tenant_id=tenant_id)
    db_session.expire_all()

    instance_ids = db_session.scalars(
        sa.select(ProcessInstanceModel.id)
        .where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
        .order_by(ProcessInstanceModel.id)
    ).all()
    assert len(instance_ids) == 2
    assert instance_ids[0] != instance_ids[1]
    for instance_id in instance_ids:
        task_ids = _instance_task_ids(db_session, tenant_id, instance_id)
        assert "Task_record" in task_ids
        assert "Task_Review_run" in task_ids

    recurring_jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(recurring_jobs) == 1
    assert recurring_jobs[0].id == recurring_job_id
    assert recurring_jobs[0].run_at > first_next_run_at
    assert recurring_jobs[0].run_at > second_fire_lower_bound
    assert recurring_jobs[0].run_at.minute % 5 == 0
    assert recurring_jobs[0].run_at.second == 0

    db_session.commit()
    paused = client.put(model_url, headers=headers, json={"status": "paused"})
    assert paused.status_code == 200, paused.get_json()
    assert _timer_jobs(db_session, tenant_id, model_id) == []


def test_cron_timer_start_with_optional_year_is_scheduled(db_session, monkeypatch, tmp_path):
    tenant_id = "timer-cron-year-tenant"
    model_id = "timers/cron-year"
    year = datetime.now(timezone.utc).year + 1
    fixture_path = (
        Path(__file__).parents[2]
        / "fixtures"
        / "timer_start"
        / "row06-timer-start-cron.bpmn"
    )
    bpmn = fixture_path.read_text(encoding="utf-8").replace(
        "'0 0/5 * * * ?'", f"'0 0/5 * * * ? {year}'"
    )
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=bpmn,
    )
    identity = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=identity["status"],
        user_id=user.id,
    )

    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(jobs) == 1
    assert jobs[0].run_at.year == year
    assert jobs[0].payload_json["timer_task"]["event_value"]["cron"] == (
        f"0 0/5 * * * ? {year}"
    )


@pytest.mark.parametrize(
    ("invalid_cycle", "expected_message"),
    [
        ("'0 0/5 * * *'", "six required fields"),
        ("'0 0/5 * * * 99'", "day-of-month"),
        ("'0 0/5 * * * ? 2200'", "1970 and 2199"),
        ("'not a cron expression'", "iso 8601"),
    ],
)
@pytest.mark.parametrize("api_version", ("v1.0", "v2.0"))
def test_invalid_timer_start_publish_returns_validation_error(
    client, db_session, monkeypatch, tmp_path, api_version, invalid_cycle, expected_message
):
    tenant_id = "timer-invalid-cron-tenant"
    model_id = "timers/invalid-cron"
    fixture_path = (
        Path(__file__).parents[2]
        / "fixtures"
        / "timer_start"
        / "row06-timer-start-cron.bpmn"
    )
    valid_bpmn = fixture_path.read_text(encoding="utf-8")
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=valid_bpmn,
    )
    sync_groups(
        db_session,
        user=user,
        group_identifiers=[f"{tenant_id}:editor"],
        tenant_id=tenant_id,
    )
    from m8flow_core.services.authorization import ensure_v1_role as ensure_core_v1_role

    ensure_core_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    headers = {"Authorization": f"Bearer {encode_auth_token(user=user)}"}
    model_url = f"/{api_version}/m8flow/process-models/{model_id.replace('/', ':')}"

    invalid_bpmn = valid_bpmn.replace("'0 0/5 * * * ?'", invalid_cycle)
    saved = client.put(
        f"{model_url}/files/timer.bpmn",
        headers=headers,
        data=invalid_bpmn.encode("utf-8"),
        content_type="application/octet-stream",
    )
    assert saved.status_code == 200, saved.get_json()

    definition_state_before_publish = db_session.execute(
        sa.select(
            BpmnProcessDefinitionModel.id,
            BpmnProcessDefinitionModel.process_xml_digest,
            BpmnProcessDefinitionModel.properties_json,
        ).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.properties_json[
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
            ].as_string()
            == model_id,
        )
    ).all()
    published = client.put(model_url, headers=headers, json={"status": "published"})
    assert published.status_code == 400
    body = published.get_json()
    assert body["error_code"] == "validation_error"
    assert "cron" in body["message"].lower()
    assert expected_message in body["message"].lower()
    assert catalog.process_model_status(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
    ) == catalog.PROCESS_MODEL_STATUS_DRAFT
    assert _timer_jobs(db_session, tenant_id, model_id) == []
    db_session.expire_all()
    definition_state_after_publish = db_session.execute(
        sa.select(
            BpmnProcessDefinitionModel.id,
            BpmnProcessDefinitionModel.process_xml_digest,
            BpmnProcessDefinitionModel.properties_json,
        ).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.properties_json[
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY
            ].as_string()
            == model_id,
        )
    ).all()
    assert definition_state_after_publish == definition_state_before_publish


def test_failed_timer_started_instance_does_not_stop_later_occurrences(
    db_session, monkeypatch, tmp_path
):
    tenant_id = "timer-failure-tenant"
    model_id = "timers/failing"
    user = _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_id,
        model_id=model_id,
        bpmn=FAILING_TIMER_START_BPMN,
    )
    identity = catalog.update_process_model_metadata(
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_id,
        process_model_identifier=model_id,
        status=identity["status"],
        user_id=user.id,
    )

    now = datetime.now(timezone.utc)
    next_occurrence = next(
        job for job in _timer_jobs(db_session, tenant_id, model_id) if job.job_type == "timer_start"
    )
    next_occurrence.run_at = now - timedelta(seconds=1)
    db_session.commit()
    _poll_twice(db_session, tenant_id=tenant_id)
    instance = db_session.scalar(
        sa.select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id
        )
    )
    assert instance is not None
    assert instance.status == "error"

    recurring = next(
        job for job in _timer_jobs(db_session, tenant_id, model_id) if job.job_type == "timer_start"
    )
    recurring.run_at = now - timedelta(seconds=1)
    db_session.commit()
    _poll_twice(db_session, tenant_id=tenant_id)
    instances = db_session.scalars(
        sa.select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id
        )
    ).all()
    assert len(instances) == 2
    assert all(instance.status == "error" for instance in instances)


def test_celery_timer_start_poll_is_tenant_isolated(
    db_session, monkeypatch, tmp_path
):
    tenant_ids = ("timer-poll-tenant-a", "timer-poll-tenant-b")
    model_id = "timers/isolated"
    for tenant_id in tenant_ids:
        user = _seed_model(
            db_session,
            monkeypatch,
            tmp_path,
            tenant_id=tenant_id,
            model_id=model_id,
        )
        identity = catalog.update_process_model_metadata(
            tenant_id=tenant_id,
            process_model_identifier=model_id,
            status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
        )
        workflow.reconcile_process_model_timer_starts(
            db_session,
            tenant_id=tenant_id,
            process_model_identifier=model_id,
            status=identity["status"],
            user_id=user.id,
        )
        next_occurrence = next(
            job
            for job in _timer_jobs(db_session, tenant_id, model_id)
            if job.job_type == "timer_start"
        )
        next_occurrence.run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()

    _poll_celery_twice(expected_jobs=2)
    db_session.expire_all()
    for tenant_id in tenant_ids:
        instances = db_session.scalars(
            sa.select(ProcessInstanceModel).where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id
            )
        ).all()
        assert len(instances) == 1
        assert instances[0].status == "user_input_required"


def test_published_timer_start_reconciliation_is_tenant_scoped_and_repeatable(
    db_session, app, monkeypatch, tmp_path
):
    from flask import g

    from m8flow_backend.services.timer_start_reconciliation import (
        find_published_timer_start_models,
        reconcile_published_timer_start_models,
    )

    model_id = "timers/upgrade-backfill"
    plain_model_id = "timers/ordinary-start"
    draft_model_id = "timers/draft"
    tenant_a = "timer-upgrade-tenant-a"
    tenant_b = "timer-upgrade-tenant-b"
    user_a = _seed_model(
        db_session, monkeypatch, tmp_path, tenant_id=tenant_a, model_id=model_id
    )
    user_b = _seed_model(
        db_session, monkeypatch, tmp_path, tenant_id=tenant_b, model_id=model_id
    )
    _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_a,
        model_id=plain_model_id,
        bpmn=PLAIN_START_BPMN,
    )
    _seed_model(
        db_session,
        monkeypatch,
        tmp_path,
        tenant_id=tenant_a,
        model_id=draft_model_id,
    )
    for tenant_id in (tenant_a, tenant_b):
        catalog.update_process_model_metadata(
            tenant_id=tenant_id,
            process_model_identifier=model_id,
            status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
        )
    catalog.update_process_model_metadata(
        tenant_id=tenant_a,
        process_model_identifier=plain_model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
    )

    with app.app_context():
        g.db_session = db_session
        g.m8flow_owns_db_session = False
        try:
            workflow.reconcile_process_model_timer_starts(
                db_session,
                tenant_id=tenant_b,
                process_model_identifier=model_id,
                status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
                user_id=user_b.id,
            )
            db_session.commit()
            tenant_b_jobs_before = _timer_jobs(db_session, tenant_b, model_id)
            assert len(tenant_b_jobs_before) == 1
            tenant_b_job_id = tenant_b_jobs_before[0].id
            tenant_b_next_fire = tenant_b_jobs_before[0].run_at

            assert find_published_timer_start_models(
                db_session, tenant_id=tenant_a
            ) == [model_id]
            assert _timer_jobs(db_session, tenant_a, model_id) == []

            dry_run = reconcile_published_timer_start_models(
                db_session,
                tenant_id=tenant_a,
                user_id=user_a.id,
                apply=False,
            )
            assert dry_run.candidates == [model_id]
            assert dry_run.reconciled == []
            assert _timer_jobs(db_session, tenant_a, model_id) == []

            first = reconcile_published_timer_start_models(
                db_session,
                tenant_id=tenant_a,
                user_id=user_a.id,
                apply=True,
            )
            db_session.expire_all()
            assert first.candidates == [model_id]
            assert first.reconciled == [model_id]
            assert first.failures == {}

            jobs = _timer_jobs(db_session, tenant_a, model_id)
            assert len(jobs) == 1
            job_id = jobs[0].id
            next_fire = jobs[0].run_at
            tenant_b_jobs_after_first = _timer_jobs(db_session, tenant_b, model_id)
            assert len(tenant_b_jobs_after_first) == 1
            assert tenant_b_jobs_after_first[0].id == tenant_b_job_id
            assert tenant_b_jobs_after_first[0].run_at == tenant_b_next_fire

            second = reconcile_published_timer_start_models(
                db_session,
                tenant_id=tenant_a,
                user_id=user_a.id,
                apply=True,
            )
            db_session.expire_all()
            assert second.reconciled == [model_id]
            assert second.failures == {}
            jobs_after_repeat = _timer_jobs(db_session, tenant_a, model_id)
            assert len(jobs_after_repeat) == 1
            assert jobs_after_repeat[0].id == job_id
            assert jobs_after_repeat[0].run_at == next_fire
            tenant_b_jobs_after_repeat = _timer_jobs(db_session, tenant_b, model_id)
            assert len(tenant_b_jobs_after_repeat) == 1
            assert tenant_b_jobs_after_repeat[0].id == tenant_b_job_id
            assert tenant_b_jobs_after_repeat[0].run_at == tenant_b_next_fire
        finally:
            g.db_session = None


def test_reconciliation_restores_missing_job_for_published_versioned_model(
    db_session, app, monkeypatch, tmp_path
):
    from flask import g

    from m8flow_backend.catalog import versioned
    from m8flow_backend.services.timer_start_reconciliation import (
        reconcile_published_timer_start_models,
    )

    tenant_id = "timer-versioned-upgrade-tenant"
    model_id = "timers/versioned-upgrade-backfill"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username="timer-versioned-upgrade-admin",
        service="https://example.test/realms/m8flow",
        service_id="timer-versioned-upgrade-admin",
        email="timer-versioned-upgrade-admin@example.test",
    )
    ensure_membership(db_session, user, tenant)
    ensure_v1_role(
        db_session,
        tenant_id=tenant_id,
        role_name=ROLE_ADMIN,
        user_ids=[user.id],
    )
    model = versioned.create(
        db_session,
        tenant_id,
        model_id,
        files={"timer.bpmn": TIMER_START_BPMN.encode("utf-8")},
        name="Versioned upgrade backfill",
        primary="timer.bpmn",
        process_id="Process_timer_lifecycle",
    )
    versioned.publish(
        db_session,
        model,
        user_id=user.id,
        username=user.username,
    )
    db_session.commit()

    published_jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(published_jobs) == 1
    # Model the persisted state observed after an upgrade where BPMN is
    # published but the previous core never created its timer-start job.
    db_session.delete(published_jobs[0])
    db_session.commit()
    assert _timer_jobs(db_session, tenant_id, model_id) == []

    with app.app_context():
        g.db_session = db_session
        g.m8flow_owns_db_session = False
        try:
            result = reconcile_published_timer_start_models(
                db_session,
                tenant_id=tenant_id,
                user_id=user.id,
                apply=True,
            )
            db_session.expire_all()
            assert result.candidates == [model_id]
            assert result.reconciled == [model_id]
            assert result.failures == {}

            restored_jobs = _timer_jobs(db_session, tenant_id, model_id)
            assert len(restored_jobs) == 1
            restored_job_id = restored_jobs[0].id
            restored_next_fire = restored_jobs[0].run_at

            repeated = reconcile_published_timer_start_models(
                db_session,
                tenant_id=tenant_id,
                user_id=user.id,
                apply=True,
            )
            db_session.expire_all()
            assert repeated.reconciled == [model_id]
            assert repeated.failures == {}
            repeated_jobs = _timer_jobs(db_session, tenant_id, model_id)
            assert len(repeated_jobs) == 1
            assert repeated_jobs[0].id == restored_job_id
            assert repeated_jobs[0].run_at == restored_next_fire
        finally:
            g.db_session = None


def test_startup_backfill_reconciles_active_tenants_and_preserves_existing_jobs(
    db_session, app, monkeypatch, tmp_path
):
    from flask import g
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    from m8flow_backend.services.timer_start_reconciliation import (
        backfill_active_tenants_timer_start_models,
    )

    model_id = "timers/startup-backfill"
    tenant_a = "timer-startup-backfill-a"
    tenant_b = "timer-startup-backfill-b"
    user_a = _seed_model(
        db_session, monkeypatch, tmp_path, tenant_id=tenant_a, model_id=model_id
    )
    user_b = _seed_model(
        db_session, monkeypatch, tmp_path, tenant_id=tenant_b, model_id=model_id
    )
    for tenant_id in (tenant_a, tenant_b):
        catalog.update_process_model_metadata(
            tenant_id=tenant_id,
            process_model_identifier=model_id,
            status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
        )

    # Leave tenant A with membership but without any import grant. The startup
    # path should use its narrowly scoped system policy for this internal repair.
    db_session.execute(
        sa.delete(UserGroupAssignmentModel).where(
            UserGroupAssignmentModel.user_id == user_a.id
        )
    )
    db_session.commit()

    # Tenant B already has a valid pending job; its identity and scheduled time
    # must survive the all-tenant startup sweep unchanged.
    workflow.reconcile_process_model_timer_starts(
        db_session,
        tenant_id=tenant_b,
        process_model_identifier=model_id,
        status=catalog.PROCESS_MODEL_STATUS_PUBLISHED,
        user_id=user_b.id,
    )
    db_session.commit()
    tenant_b_job = _timer_jobs(db_session, tenant_b, model_id)[0]
    tenant_b_job.run_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    db_session.commit()
    tenant_b_job_id = tenant_b_job.id
    tenant_b_next_fire = tenant_b_job.run_at
    assert _timer_jobs(db_session, tenant_a, model_id) == []

    with app.app_context():
        g.db_session = db_session
        g.m8flow_owns_db_session = False
        try:
            result = backfill_active_tenants_timer_start_models(db_session)
            db_session.expire_all()

            assert result.candidates == [
                f"{tenant_a}/{model_id}",
                f"{tenant_b}/{model_id}",
            ]
            assert result.reconciled == result.candidates
            assert result.failures == {}

            tenant_a_jobs = _timer_jobs(db_session, tenant_a, model_id)
            assert len(tenant_a_jobs) == 1
            tenant_b_jobs = _timer_jobs(db_session, tenant_b, model_id)
            assert len(tenant_b_jobs) == 1
            assert tenant_b_jobs[0].id == tenant_b_job_id
            assert tenant_b_jobs[0].run_at == tenant_b_next_fire
        finally:
            g.db_session = None


def _rules_dmn(decision_id: str, output: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="Defs_{decision_id}"
 name="rules" namespace="https://example.test/dmn">
  <decision id="{decision_id}" name="{decision_id}">
    <decisionTable id="T_{decision_id}">
      <input id="I_{decision_id}"><inputExpression id="E_{decision_id}" typeRef="integer"><text>1</text></inputExpression></input>
      <output id="O_{decision_id}" name="{output}" typeRef="string" />
      <rule id="R_{decision_id}"><inputEntry id="IE_{decision_id}"><text>1</text></inputEntry>
        <outputEntry id="OE_{decision_id}"><text>"{decision_id}"</text></outputEntry></rule>
    </decisionTable>
  </decision>
</definitions>
"""


TIMER_TWO_DECISIONS_BPMN = TIMER_START_BPMN.replace(
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"',
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
    ' xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"',
).replace(
    '<bpmn:sequenceFlow id="flow_start_task" sourceRef="Start_timer" targetRef="Task_review" />',
    '<bpmn:sequenceFlow id="flow_start_route" sourceRef="Start_timer" targetRef="Decide_route" />'
    '<bpmn:businessRuleTask id="Decide_route"><bpmn:extensionElements>'
    "<spiffworkflow:calledDecisionId>route_decision</spiffworkflow:calledDecisionId>"
    "</bpmn:extensionElements></bpmn:businessRuleTask>"
    '<bpmn:sequenceFlow id="flow_route_risk" sourceRef="Decide_route" targetRef="Decide_risk" />'
    '<bpmn:businessRuleTask id="Decide_risk"><bpmn:extensionElements>'
    "<spiffworkflow:calledDecisionId>risk_decision</spiffworkflow:calledDecisionId>"
    "</bpmn:extensionElements></bpmn:businessRuleTask>"
    '<bpmn:sequenceFlow id="flow_risk_task" sourceRef="Decide_risk" targetRef="Task_review" />',
).replace(
    '<bpmn:userTask id="Task_review" name="Review timer occurrence" />',
    '<bpmn:scriptTask id="Task_review" name="Finish"><bpmn:script>pass</bpmn:script></bpmn:scriptTask>',
).replace("'R/PT5M'", "'R1/PT5M'")


def test_startup_backfill_schedules_a_disk_only_model_with_two_dmn_files(
    db_session, app, monkeypatch, tmp_path
):
    """A disk-only timer model that needs decision sources is deployed from a
    baseline release, so its timer is scheduled and each run gets every decision."""
    from flask import g
    from m8flow_core import api
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    from m8flow_backend.catalog import decisions
    from m8flow_backend.services.timer_start_reconciliation import (
        backfill_active_tenants_timer_start_models,
    )

    if not decisions.supported():
        pytest.skip("The installed m8flow-core has no decision sources")
    decisions.clear_cache()
    decisions.install_resolver_at_boot()
    model_id = "timers/disk-two-dmn"
    tenant_id = "timer-disk-two-dmn"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=f"timer-admin-{tenant_id}",
        service="https://example.test/realms/m8flow",
        service_id=f"timer-admin-{tenant_id}",
        email=f"timer-admin-{tenant_id}@example.test",
    )
    ensure_membership(db_session, user, tenant)
    catalog.add_process_model(
        {
            "id": model_id,
            "display_name": "Disk timer with two DMN files",
            "status": catalog.PROCESS_MODEL_STATUS_PUBLISHED,
            "primary_file_name": "timer.bpmn",
        },
        tenant_id=tenant_id,
    )
    for name, body in {
        "timer.bpmn": TIMER_TWO_DECISIONS_BPMN,
        "route.dmn": _rules_dmn("route_decision", "route"),
        "risk.dmn": _rules_dmn("risk_decision", "risk"),
    }.items():
        catalog.write_spec_file(
            tenant_id=tenant_id, path=model_id, file_name=name, content=body.encode("utf-8")
        )
    # No import grant: the startup backfill's own policy must cover the import.
    db_session.execute(
        sa.delete(UserGroupAssignmentModel).where(UserGroupAssignmentModel.user_id == user.id)
    )
    db_session.commit()
    assert versions.state(db_session, tenant_id, model_id) is None

    try:
        with app.app_context():
            g.db_session = db_session
            g.m8flow_owns_db_session = False
            try:
                result = backfill_active_tenants_timer_start_models(db_session)
                db_session.expire_all()

                key = f"{tenant_id}/{model_id}"
                assert result.failures == {}
                assert key in result.reconciled
                model = versions.state(db_session, tenant_id, model_id)
                assert (model.status, model.latest_version) == ("published", 1)
                jobs = _timer_jobs(db_session, tenant_id, model_id)
                assert len(jobs) == 1
                definition = db_session.get(
                    BpmnProcessDefinitionModel, jobs[0].bpmn_process_definition_id
                )
                assert definition.bpmn_version_control_type == "m8flow_release"

                jobs[0].run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                db_session.commit()
                _poll_twice(db_session, tenant_id=tenant_id)
                instance = db_session.scalars(
                    sa.select(ProcessInstanceModel).where(
                        ProcessInstanceModel.m8f_tenant_id == tenant_id
                    )
                ).one()
                import json

                assert instance.status == "complete"
                data = json.loads(instance.workflow_state_json)["data"]
                assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")
            finally:
                g.db_session = None
    finally:
        decisions.clear_cache()
        getattr(api, "set_default_decision_source_resolver")(None)


def _run_startup_backfill(app, db_session):
    from flask import g

    from m8flow_backend.services.timer_start_reconciliation import (
        backfill_active_tenants_timer_start_models,
    )

    with app.app_context():
        g.db_session = db_session
        g.m8flow_owns_db_session = False
        try:
            result = backfill_active_tenants_timer_start_models(db_session)
        finally:
            g.db_session = None
    db_session.expire_all()
    return result


def _fire_timer_and_read_data(db_session, tenant_id: str, model_id: str) -> dict:
    import json

    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert len(jobs) == 1
    jobs[0].run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    _poll_twice(db_session, tenant_id=tenant_id)
    instance = db_session.scalars(
        sa.select(ProcessInstanceModel)
        .where(ProcessInstanceModel.m8f_tenant_id == tenant_id)
        .order_by(ProcessInstanceModel.id.desc())
    ).first()
    assert instance.status == "complete"
    return json.loads(instance.workflow_state_json)["data"]


@pytest.fixture()
def decision_resolver():
    from m8flow_core import api

    from m8flow_backend.catalog import decisions

    if not decisions.supported():
        pytest.skip("The installed m8flow-core has no decision sources")
    decisions.clear_cache()
    decisions.install_resolver_at_boot()
    yield
    decisions.clear_cache()
    getattr(api, "set_default_decision_source_resolver")(None)


def test_startup_backfill_restores_a_designer_published_timer_with_two_dmn_files(
    db_session, app, monkeypatch, tmp_path, decision_resolver
):
    """Published from the Designer: no DMN on disk, and the working copy may be
    a draft. A missing timer job is restored from the published release, with
    its decisions, not from the disk folder."""
    from m8flow_backend.catalog import versioned

    model_id = "timers/designer-two-dmn"
    tenant_id = "timer-designer-two-dmn"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=f"timer-admin-{tenant_id}",
        service="https://example.test/realms/m8flow",
        service_id=f"timer-admin-{tenant_id}",
        email=f"timer-admin-{tenant_id}@example.test",
    )
    ensure_membership(db_session, user, tenant)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name=ROLE_ADMIN, user_ids=[user.id])
    model = versioned.create(
        db_session,
        tenant_id,
        model_id,
        name="Designer timer",
        files={
            "timer.bpmn": TIMER_TWO_DECISIONS_BPMN.encode(),
            "route.dmn": _rules_dmn("route_decision", "route").encode(),
            "risk.dmn": _rules_dmn("risk_decision", "risk").encode(),
        },
        primary="timer.bpmn",
    )
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.commit()
    # An unpublished draft must not be what the timer runs.
    model = versioned.for_write(db_session, tenant_id, model_id)
    versioned.write_file(model, "risk.dmn", _rules_dmn("risk_decision", "draft").encode())
    db_session.commit()
    published_job = _timer_jobs(db_session, tenant_id, model_id)[0]
    published_definition_id = published_job.bpmn_process_definition_id
    definitions_before = db_session.scalar(
        sa.select(sa.func.count(BpmnProcessDefinitionModel.id)).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id
        )
    )

    # An unchanged job keeps its identity and next-fire time.
    assert _run_startup_backfill(app, db_session).failures == {}
    assert _timer_jobs(db_session, tenant_id, model_id)[0].id == published_job.id

    db_session.execute(sa.delete(SchedulerJobModel).where(SchedulerJobModel.m8f_tenant_id == tenant_id))
    db_session.commit()
    result = _run_startup_backfill(app, db_session)

    assert result.failures == {}
    jobs = _timer_jobs(db_session, tenant_id, model_id)
    assert [job.bpmn_process_definition_id for job in jobs] == [published_definition_id]
    assert db_session.scalar(
        sa.select(sa.func.count(BpmnProcessDefinitionModel.id)).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id
        )
    ) == definitions_before
    data = _fire_timer_and_read_data(db_session, tenant_id, model_id)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


def test_a_disk_model_imported_for_its_decisions_keeps_its_timer_across_restarts(
    db_session, app, monkeypatch, tmp_path, decision_resolver
):
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    model_id = "timers/disk-restart"
    tenant_id = "timer-disk-restart"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=f"timer-admin-{tenant_id}",
        service="https://example.test/realms/m8flow",
        service_id=f"timer-admin-{tenant_id}",
        email=f"timer-admin-{tenant_id}@example.test",
    )
    ensure_membership(db_session, user, tenant)
    catalog.add_process_model(
        {
            "id": model_id,
            "display_name": "Disk timer",
            "status": catalog.PROCESS_MODEL_STATUS_PUBLISHED,
            "primary_file_name": "timer.bpmn",
        },
        tenant_id=tenant_id,
    )
    for name, body in {
        "timer.bpmn": TIMER_TWO_DECISIONS_BPMN,
        "route.dmn": _rules_dmn("route_decision", "route"),
        "risk.dmn": _rules_dmn("risk_decision", "risk"),
    }.items():
        catalog.write_spec_file(
            tenant_id=tenant_id, path=model_id, file_name=name, content=body.encode("utf-8")
        )
    db_session.execute(
        sa.delete(UserGroupAssignmentModel).where(UserGroupAssignmentModel.user_id == user.id)
    )
    db_session.commit()

    assert _run_startup_backfill(app, db_session).failures == {}
    assert versions.state(db_session, tenant_id, model_id) is not None
    # A later restart finds the timer job gone.
    db_session.execute(sa.delete(SchedulerJobModel).where(SchedulerJobModel.m8f_tenant_id == tenant_id))
    db_session.commit()

    assert _run_startup_backfill(app, db_session).failures == {}
    data = _fire_timer_and_read_data(db_session, tenant_id, model_id)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")
