# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal broadcast through the real host, migrations and tenant RLS."""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, select, text

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.signals import SignalDeliveryModel

from m8flow_backend import workflow

from .signal_broadcast_support import (
    exercise_broadcast,
    exercise_catalog_signal_upgrade,
    exercise_event_subprocess_broadcast,
    exercise_multifile_start_release,
    exercise_multifile_start_timer_reconciliation,
    exercise_saturated_scheduler,
    exercise_start_across_published_models,
    exercise_start_delivery_retry,
    exercise_start_lifecycle,
    exercise_start_with_call_activity,
    exercise_tenant_poll_rotation,
    exercise_unresolved_catalog_signal_upgrade,
    publish_model,
    signal_model,
)
from .support import new_tenant_id, provision_member, tenant_session


pytestmark = pytest.mark.usefixtures("host_db")


@pytest.mark.parametrize("throw_kind", ["throw", "end"])
@pytest.mark.parametrize("catch_kind", ["catch", "boundary", "gateway"])
def test_broadcast_three_instances_and_signal_start_exactly_once(throw_kind, catch_kind):
    exercise_broadcast(throw_kind=throw_kind, catch_kind=catch_kind)


def test_celery_poller_drains_durable_broadcast_in_bounded_batches():
    exercise_broadcast(use_celery=True, limit=1)


def test_signal_throw_starts_two_published_models_exactly_once():
    exercise_start_across_published_models()


def test_signal_start_runs_its_call_activity():
    exercise_start_with_call_activity()


def test_failed_signal_start_delivery_retries_exactly_once():
    exercise_start_delivery_retry()


def test_concurrent_signal_start_polls_deliver_exactly_once():
    tenant_id = new_tenant_id("concurrent-signal-start")
    receiver_model = "signals/start"
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, receiver_model, signal_model("start", signal_id="start_notice"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw", signal_id="throw_notice"))
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")

    deliveries = select(SignalDeliveryModel).where(SignalDeliveryModel.m8f_tenant_id == tenant_id)
    instances = select(ProcessInstanceModel).where(
        ProcessInstanceModel.m8f_tenant_id == tenant_id,
        ProcessInstanceModel.process_model_identifier == receiver_model,
    )
    with tenant_session(tenant_id) as session:
        delivery = session.scalars(deliveries).one()
        assert delivery.status == "pending"
        assert delivery.attempts == 0
        delivery_id = delivery.id
        assert session.scalars(instances).all() == []

    receipt_ready = Event()
    second_pid = Queue(maxsize=1)
    overlap_observed = Event()

    def first_poll():
        with tenant_session(tenant_id) as session:
            first_pid = session.scalar(text("SELECT pg_backend_pid()"))

            @event.listens_for(session, "before_flush")
            def wait_for_overlapping_poll(flushing_session, _flush_context, _instances):
                if receipt_ready.is_set() or not any(
                    isinstance(row, SignalDeliveryModel) and row.id == delivery_id and row.status == "delivered"
                    for row in flushing_session.dirty
                ):
                    return
                # Keep the first real delivery transaction open while the other
                # worker attempts the same tenant poll. Observe the lock wait in
                # PostgreSQL instead of relying on a scheduling delay.
                receipt_ready.set()
                other_pid = second_pid.get(timeout=10)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    blocked = flushing_session.connection().scalar(text(
                        "SELECT :first_pid = ANY(pg_blocking_pids(:second_pid))"
                    ), {"first_pid": first_pid, "second_pid": other_pid})
                    if blocked:
                        overlap_observed.set()
                        return
                    time.sleep(0.02)
                raise AssertionError("Second Signal Start poll did not overlap the delivery transaction")

            return workflow.run_due(session, tenant_id=tenant_id, worker_id="signal-worker-1")

    def second_poll():
        with tenant_session(tenant_id) as session:
            session.execute(text("SET LOCAL lock_timeout = '20s'"))
            second_pid.put(session.scalar(text("SELECT pg_backend_pid()")))
            assert receipt_ready.wait(timeout=15)
            return workflow.run_due(session, tenant_id=tenant_id, worker_id="signal-worker-2")

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(first_poll)
        second = workers.submit(second_poll)
        assert (first.result(timeout=30), second.result(timeout=30)) == (1, 0)
    assert overlap_observed.is_set()

    with tenant_session(tenant_id) as session:
        receiver = session.scalars(instances).one()
        delivery = session.scalars(deliveries).one()
        assert receiver.status == "complete"
        assert (delivery.id, delivery.status, delivery.attempts) == (delivery_id, "delivered", 1)
        assert delivery.process_instance_id == receiver.id
        assert delivery.delivered_at is not None
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        assert session.scalars(instances).one().id == receiver.id
        assert session.scalars(deliveries).one().id == delivery_id


def test_upgrade_from_main_reconciles_catalog_signal_starts(host_db, monkeypatch):
    def migrate():
        cfg = Config()
        cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
        with monkeypatch.context() as mp:
            mp.setenv("M8FLOW_BACKEND_DATABASE_URI", host_db.admin_uri)
            command.downgrade(cfg, "core_signal_start_progress")
            command.upgrade(cfg, "head")

    exercise_catalog_signal_upgrade(migrate)


def test_upgrade_preserves_unresolved_catalog_signal_starts(host_db, monkeypatch, caplog):
    def migrate():
        cfg = Config()
        cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
        with monkeypatch.context() as mp:
            mp.setenv("M8FLOW_BACKEND_DATABASE_URI", host_db.admin_uri)
            command.downgrade(cfg, "core_task_retry_attempt")
            command.upgrade(cfg, "head")

    exercise_unresolved_catalog_signal_upgrade(migrate, caplog)


@pytest.mark.parametrize("interrupting", [True, False], ids=["interrupting", "non-interrupting"])
def test_celery_broadcast_reaches_event_subprocess_in_another_instance(interrupting):
    exercise_event_subprocess_broadcast(interrupting=interrupting)


def test_busy_tenant_cannot_starve_another_tenants_signal_delivery():
    exercise_tenant_poll_rotation()


@pytest.mark.parametrize("status", ["paused", "draft", "deleted"])
def test_signal_starts_follow_model_lifecycle(status):
    exercise_start_lifecycle(status)


def test_signal_starts_follow_all_published_files_and_captured_release():
    exercise_multifile_start_release()


@pytest.mark.parametrize("definition_metadata", ["intact", "partial_digest_mismatch", "digest_mismatch", "unresolved"])
def test_timer_reconciliation_preserves_secondary_signal_start(definition_metadata, caplog):
    exercise_multifile_start_timer_reconciliation(definition_metadata)
    assert ("BPMN definition digests for published release" in caplog.text) == (definition_metadata != "intact")


@pytest.mark.parametrize("limit", [1, 2, 3])
@pytest.mark.parametrize("use_celery", [False, True])
def test_busy_scheduler_cannot_starve_signal_deliveries(limit, use_celery):
    exercise_saturated_scheduler(limit=limit, use_celery=use_celery)
