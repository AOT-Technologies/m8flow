# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Scheduler jobs core creates for timers, run through the host under RLS.

Mirrors ``scheduler.poll_due_jobs``: one tenant bound into the context per
batch, ``workflow.run_due`` given that tenant. ``now`` only selects which jobs
are due; the engine evaluates the timer itself against the wall clock, so the
fixture's timer is two seconds and the test waits for the job's own
``run_at`` rather than a fixed sleep.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest
import sqlalchemy as sa

from .support import new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

MODEL = "timers/approval"


def _run_due(tenant_id: str, now: datetime) -> int:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return workflow.run_due(session, now=now, worker_id="integration", tenant_id=tenant_id)


def _wait_for_due_timer(poll: Callable[[], int], *, timeout_seconds: float = 15.0) -> int:
    deadline = time.monotonic() + timeout_seconds
    while True:
        processed = poll()
        if processed:
            return processed

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            pytest.fail(f"Timer poll did not process a due job within {timeout_seconds:g} seconds.")
        time.sleep(min(0.05, remaining))


def test_concurrent_celery_polls_reserve_distinct_starting_tenants(monkeypatch):
    from m8flow_backend import scheduler, workflow

    tenant_ids = ["concurrent-a", "concurrent-b"]
    monkeypatch.setattr(scheduler, "_active_tenant_ids", lambda session: tenant_ids)
    processing = Barrier(2, timeout=10)
    first_tenants = []

    def process_batch(session, *, tenant_id, limit, **kwargs):
        first_tenants.append(tenant_id)
        processing.wait()
        return limit

    monkeypatch.setattr(workflow, "_run_due_bounded", process_batch)
    with ThreadPoolExecutor(max_workers=2) as workers:
        polls = [workers.submit(scheduler.poll_due_jobs, limit=2) for _ in tenant_ids]
        assert [poll.result() for poll in polls] == [2, 2]
    assert sorted(first_tenants) == tenant_ids


def test_intermediate_timer_waits_until_due_then_releases_the_user_task():
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    from m8flow_backend import workflow

    tenant_id = new_tenant_id("timer")
    other_tenant = new_tenant_id("timer-other")
    with tenant_session(other_tenant) as session:
        provision_member(session, tenant_id=other_tenant, role="editor")
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture="timer_then_approval.bpmn")
    with tenant_session(tenant_id) as session:
        instance = workflow.start(session, tenant_id=tenant_id, user_id=editor.id, process_model_identifier=MODEL)

    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance.id).status == "waiting"
        assert workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=editor.id) == []
        (job,) = session.scalars(
            sa.select(SchedulerJobModel).where(SchedulerJobModel.process_instance_id == instance.id)
        ).all()
        job_type, run_at = job.job_type, job.run_at
    assert job_type == "intermediate_timer"

    # Before run_at nothing is due; another tenant's poll never picks the job up.
    assert _run_due(tenant_id, run_at - timedelta(seconds=1)) == 0
    assert _run_due(other_tenant, run_at + timedelta(hours=1)) == 0

    assert _wait_for_due_timer(lambda: _run_due(tenant_id, datetime.now(timezone.utc))) == 1

    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance.id).status == "user_input_required"
        titles = [t.task_title for t in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=editor.id)]
        remaining = session.scalars(
            sa.select(SchedulerJobModel.id).where(SchedulerJobModel.process_instance_id == instance.id)
        ).all()
    assert titles == ["Approve"]
    assert remaining == []


def test_celery_poll_task_releases_an_expired_intermediate_timer():
    """The registered Celery task executes the same due timer path as the worker."""
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    from m8flow_backend import workflow
    from m8flow_backend.scheduler import poll_due_task

    tenant_id = new_tenant_id("celery-timer")
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture="timer_then_approval.bpmn")
    with tenant_session(tenant_id) as session:
        instance = workflow.start(
            session,
            tenant_id=tenant_id,
            user_id=editor.id,
            process_model_identifier=MODEL,
        )

    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance.id).status == "waiting"
        (job,) = session.scalars(
            sa.select(SchedulerJobModel).where(SchedulerJobModel.process_instance_id == instance.id)
        ).all()
        assert job.job_type == "intermediate_timer"

    assert _wait_for_due_timer(lambda: poll_due_task.apply().get()) == 1
    # A second poll (for example, overlapping scheduler ticks during a restart)
    # must not execute the same due job or create another downstream task.
    assert poll_due_task.apply().get() == 0

    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance.id).status == "user_input_required"
        titles = [
            task.task_title
            for task in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=editor.id)
        ]
        remaining = session.scalars(
            sa.select(SchedulerJobModel.id).where(SchedulerJobModel.process_instance_id == instance.id)
        ).all()
    assert titles == ["Approve"]
    assert remaining == []


def test_celery_poll_task_processes_due_timers_for_multiple_tenants_isolated():
    """One Beat poll handles each tenant's due timer without crossing tenant data."""
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    from m8flow_backend import workflow
    from m8flow_backend.scheduler import poll_due_task

    tenant_ids = [new_tenant_id("celery-multi-a"), new_tenant_id("celery-multi-b")]
    instances: dict[str, tuple[int, int]] = {}
    due_times: list[datetime] = []

    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            editor = provision_member(session, tenant_id=tenant_id, role="editor")
            save_model(
                session,
                tenant_id=tenant_id,
                user_id=editor.id,
                path=MODEL,
                fixture="timer_then_approval.bpmn",
            )
        with tenant_session(tenant_id) as session:
            instance = workflow.start(
                session,
                tenant_id=tenant_id,
                user_id=editor.id,
                process_model_identifier=MODEL,
            )
            instances[tenant_id] = (instance.id, editor.id)

        # The engine evaluates its persisted BPMN timer against the wall clock;
        # backdating only the scheduler job does not make that timer expire.
        with tenant_session(tenant_id) as session:
            (job,) = session.scalars(
                sa.select(SchedulerJobModel).where(
                    SchedulerJobModel.process_instance_id == instance.id
                )
            ).all()
            assert job.job_type == "intermediate_timer"
            due_times.append(job.run_at)

    time.sleep(max(0.0, (max(due_times) - datetime.now(timezone.utc)).total_seconds()) + 0.05)
    assert poll_due_task.apply().get() == 2

    for index, tenant_id in enumerate(tenant_ids):
        instance_id, editor_id = instances[tenant_id]
        other_instance_id = instances[tenant_ids[1 - index]][0]
        with tenant_session(tenant_id) as session:
            instance = session.get(ProcessInstanceModel, instance_id)
            assert instance is not None
            assert instance.status == "user_input_required"
            # The other tenant's row is hidden by RLS in this tenant's session.
            assert session.get(ProcessInstanceModel, other_instance_id) is None

            tasks = workflow.list_pending_tasks(
                session,
                tenant_id=tenant_id,
                user_id=editor_id,
            )
            assert [task.task_title for task in tasks] == ["Approve"]
            remaining_jobs = session.scalars(
                sa.select(SchedulerJobModel.id).where(
                    SchedulerJobModel.process_instance_id == instance_id
                )
            ).all()
            assert remaining_jobs == []


def test_celery_signal_poll_starts_only_the_publishing_tenant_receiver():
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.catalog import versioned, versions
    from m8flow_backend.scheduler import poll_due_task

    samples = Path(__file__).resolve().parents[3] / "docs/examples/signal-starts"
    receiver = "signals/receiver"
    sender = "signals/sender"
    tenants = (new_tenant_id("signal-a"), new_tenant_id("signal-b"))
    editors = {}
    for tenant_id in tenants:
        with tenant_session(tenant_id) as session:
            editor = provision_member(session, tenant_id=tenant_id, role="editor")
            editors[tenant_id] = editor.id
            for model_id, sample in ((receiver, "receive-signal-a"), (sender, "send-signal-a")):
                source = samples / f"{sample}.bpmn"
                model = versions.initialize(
                    session, tenant_id, model_id, versions.snapshot({source.name: source.read_bytes()}, primary=source.name),
                    display_name=sample,
                )
                versioned.publish(session, model, user_id=editor.id, username=editor.username)

    def receiver_count(tenant_id):
        with tenant_session(tenant_id) as session:
            # RLS supplies the tenant predicate for this count.
            return session.scalar(sa.select(sa.func.count()).select_from(ProcessInstanceModel).where(
                ProcessInstanceModel.process_model_identifier == receiver,
            ))

    assert tuple(receiver_count(tenant) for tenant in tenants) == (0, 0)
    for tenant_id, expected in zip(tenants, ((1, 0), (1, 1)), strict=True):
        with tenant_session(tenant_id) as session:
            instance = workflow.start(
                session, tenant_id=tenant_id, user_id=editors[tenant_id], process_model_identifier=sender,
            )
            assert instance.status == "complete"
        assert poll_due_task.apply().get() >= 1
        assert poll_due_task.apply().get() == 0
        assert tuple(receiver_count(tenant) for tenant in tenants) == expected
