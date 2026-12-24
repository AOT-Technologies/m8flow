# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Broadcast acceptance scenarios shared by SQLite and PostgreSQL/RLS tests."""

import time
from datetime import datetime, timedelta, timezone

from flask import Flask
from sqlalchemy import event, select

from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.scheduler_job import SchedulerJobModel
from m8flow_core.models.signals import (
    SignalDeliveryModel, SignalPublicationModel, SignalRegistryStateModel, SignalSubscriptionModel,
)

from m8flow_backend import workflow
from m8flow_backend.catalog import versioned, versions
from m8flow_backend.models.native import ConfigurationModel
from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases
from m8flow_backend.scheduler import _POLL_CURSOR_KEY, poll_due_jobs
from m8flow_backend.services.timer_start_reconciliation import reconcile_published_timer_start_models

from .signal_event_subprocess_support import SignalRuntime
from .signal_event_subprocess_support import signal_model as signal_handler_model
from .support import FIXTURES, new_tenant_id, provision_member, tenant_session


def signal_model(kind: str, *, signal: str = "Notice", signal_id: str = "notice") -> str:
    def flow(source, target):
        return f'<sequenceFlow id="{source}_{target}" sourceRef="{source}" targetRef="{target}"/>'

    event = f'<signalEventDefinition signalRef="{signal_id}"/>'
    if kind == "start":
        body = f'<startEvent id="start">{event}</startEvent>' + flow("start", "end")
    else:
        body = '<startEvent id="start"/>' + flow("start", "event")
        if kind == "end":
            body += f'<endEvent id="event">{event}</endEvent>'
        elif kind == "boundary":
            body += '<userTask id="event"/>' + flow("event", "end")
            body += f'<boundaryEvent id="boundary" attachedToRef="event">{event}</boundaryEvent>'
            body += flow("boundary", "end")
        elif kind == "gateway":
            body += '<eventBasedGateway id="event"/>' + flow("event", "catch")
            body += f'<intermediateCatchEvent id="catch">{event}</intermediateCatchEvent>' + flow("catch", "end")
            body += flow("event", "other")
            body += (
                '<intermediateCatchEvent id="other"><signalEventDefinition signalRef="other_notice"/>'
                '</intermediateCatchEvent>' + flow("other", "end")
            )
        else:
            tag = "intermediateCatchEvent" if kind == "catch" else "intermediateThrowEvent"
            body += f'<{tag} id="event">{event}</{tag}>' + flow("event", "end")
    if kind != "end":
        body += '<endEvent id="end"/>'
    return (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signals">'
        f'<signal id="{signal_id}" name="{signal}"/><signal id="other_notice" name="Other"/>'
        '<process id="process" isExecutable="true">'
        + body + '</process></definitions>'
    )


def publish_model(session, tenant_id, user_id, model_id, xml):
    model = versioned.create(
        session, tenant_id, model_id, files={"signal.bpmn": xml.encode()}, name=model_id, primary="signal.bpmn",
    )
    versioned.publish(session, model, user_id=user_id, username=f"editor-{tenant_id}")
    return model


def _start_due_timers(tenant_id, user_id, count):
    timer_ids = []
    for _ in range(count):
        with tenant_session(tenant_id) as session:
            timer_ids.append(workflow.start(
                session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/timer",
            ).id)
    with tenant_session(tenant_id) as session:
        jobs = list(session.scalars(select(SchedulerJobModel).where(
            SchedulerJobModel.m8f_tenant_id == tenant_id,
        )))
        assert len(jobs) == len(timer_ids)
        latest_due = max(job.run_at.replace(tzinfo=timezone.utc) for job in jobs)
    delay = (latest_due - datetime.now(timezone.utc)).total_seconds()
    assert delay < 10
    if delay > 0:
        time.sleep(delay + 0.05)
    return timer_ids


def exercise_saturated_scheduler(*, limit, use_celery=False):
    """Both queues advance on repeated polls with more due jobs than the limit."""
    tenant_id = new_tenant_id("busy-signals")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/wait", signal_model("catch"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
        publish_model(session, tenant_id, user_id, "signals/timer", (
            FIXTURES / "timer_then_approval.bpmn"
        ).read_text(encoding="utf-8"))
    timer_ids = _start_due_timers(tenant_id, user_id, 3 * max(2, limit))

    for poll in range(2):
        with tenant_session(tenant_id) as session:
            listener_id = workflow.start(
                session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/wait",
            ).id
        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
        if use_celery:
            count = poll_due_jobs(limit=limit)
        else:
            with tenant_session(tenant_id) as session:
                count = workflow.run_due(session, tenant_id=tenant_id, limit=limit)
        assert count == max(2, limit)
        with tenant_session(tenant_id) as session:
            assert session.get(ProcessInstanceModel, listener_id).status == "complete"
            timers = list(session.scalars(select(ProcessInstanceModel).where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
                ProcessInstanceModel.id.in_(timer_ids),
            )))
            assert sum(instance.status == "user_input_required" for instance in timers) == (
                (poll + 1) * (max(2, limit) - 1)
            )
            assert sum(instance.status == "waiting" for instance in timers) > limit
            assert set(session.scalars(select(SignalDeliveryModel.status).where(
                SignalDeliveryModel.m8f_tenant_id == tenant_id,
            ))) == {"delivered"}
    # PostgreSQL tests share a database across cases. Leave no due work for a
    # later Celery test, whose poll intentionally includes every active tenant.
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == len(timer_ids) - 2 * (max(2, limit) - 1)
        assert list(session.scalars(select(SchedulerJobModel.id).where(
            SchedulerJobModel.m8f_tenant_id == tenant_id,
        ))) == []


def exercise_tenant_poll_rotation():
    """A later tenant's signal advances while the first tenant is still busy."""
    prefix = new_tenant_id("poll-rotation")
    busy_tenant, listener_tenant = f"{prefix}-a", f"{prefix}-b"
    with tenant_session(busy_tenant) as session:
        busy_user = provision_member(session, tenant_id=busy_tenant, role="editor").id
        publish_model(session, busy_tenant, busy_user, "signals/timer", (
            FIXTURES / "timer_then_approval.bpmn"
        ).read_text(encoding="utf-8"))
    with tenant_session(listener_tenant) as session:
        listener_user = provision_member(session, tenant_id=listener_tenant, role="editor").id
        publish_model(session, listener_tenant, listener_user, "signals/wait", signal_model("catch"))
        publish_model(session, listener_tenant, listener_user, "signals/throw", signal_model("throw"))
    with tenant_session(listener_tenant) as session:
        listener_id = workflow.start(
            session, tenant_id=listener_tenant, user_id=listener_user, process_model_identifier="signals/wait",
        ).id
    with tenant_session(listener_tenant) as session:
        workflow.start(
            session, tenant_id=listener_tenant, user_id=listener_user, process_model_identifier="signals/throw",
        )
    _start_due_timers(busy_tenant, busy_user, 6)

    # Integration tests share a database. Start immediately before these two
    # adjacent tenant IDs regardless of which tenant the last test polled first.
    with tenant_session(None) as session:
        cursor = session.scalar(select(ConfigurationModel).where(ConfigurationModel.key == _POLL_CURSOR_KEY))
        if cursor is None:
            session.add(ConfigurationModel(key=_POLL_CURSOR_KEY, value=prefix))
        else:
            cursor.value = prefix

    delivery_status = select(SignalDeliveryModel.status).where(
        SignalDeliveryModel.m8f_tenant_id == listener_tenant,
        SignalDeliveryModel.process_instance_id == listener_id,
    )
    assert poll_due_jobs(limit=2, worker_id="first-worker") == 2
    with tenant_session(listener_tenant) as session:
        assert session.execute(delivery_status).scalar_one() == "pending"

    assert poll_due_jobs(limit=2, worker_id="second-worker") == 2
    with tenant_session(listener_tenant) as session:
        assert session.execute(delivery_status).scalar_one() == "delivered"
        assert session.get(ProcessInstanceModel, listener_id).status == "complete"
    with tenant_session(busy_tenant) as session:
        assert workflow.run_due(session, tenant_id=busy_tenant) >= 3


def exercise_event_subprocess_broadcast(*, interrupting):
    tenant_id = new_tenant_id("broadcast-handler")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/handler", signal_handler_model(
            None if interrupting else "false", nested=False, local_throws=False,
        ))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
    with tenant_session(tenant_id) as session:
        listener_id = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/handler",
        ).id
    listener = SignalRuntime(tenant_id, user_id, listener_id, interrupting, nested=False)
    main_id = listener.task_id("main")
    with tenant_session(tenant_id) as session:
        emitter = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw",
        )
        assert emitter.id != listener_id
        assert emitter.status == "complete"

    deliveries = select(SignalDeliveryModel.status).where(
        SignalDeliveryModel.m8f_tenant_id == tenant_id,
        SignalDeliveryModel.process_instance_id == listener_id,
    )
    with tenant_session(tenant_id) as session:
        assert session.scalars(deliveries).all() == ["pending"]
    assert listener.pending() == {main_id: "main"}

    poll_due_jobs()
    side_id = listener.task_id("side")
    expected = {side_id: "side"} if interrupting else {main_id: "main", side_id: "side"}
    assert listener.pending() == expected
    if interrupting:
        listener.assert_cancelled(main_id)

    poll_due_jobs()
    assert listener.pending() == expected
    with tenant_session(tenant_id) as session:
        assert session.scalars(deliveries).all() == ["delivered"]

    listener.complete(side_id)
    if not interrupting:
        assert listener.pending() == {main_id: "main"}
        listener.complete(main_id)
    assert listener.status() == "complete"


def exercise_broadcast(*, throw_kind="throw", catch_kind="catch", use_celery=False, limit=100):
    tenant_id = new_tenant_id("broadcast")
    foreign_tenant = new_tenant_id("foreign-broadcast")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/wait", signal_model(catch_kind, signal_id="catch_notice"))
        publish_model(session, tenant_id, user_id, "signals/start", signal_model("start", signal_id="start_notice"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model(throw_kind, signal_id="throw_notice"))
    with tenant_session(foreign_tenant) as session:
        foreign_user = provision_member(session, tenant_id=foreign_tenant, role="editor").id
        publish_model(session, foreign_tenant, foreign_user, "signals/wait", signal_model("catch", signal_id="catch_notice"))
        publish_model(session, foreign_tenant, foreign_user, "signals/start", signal_model("start", signal_id="start_notice"))
    with tenant_session(foreign_tenant) as session:
        foreign_id = workflow.start(
            session, tenant_id=foreign_tenant, user_id=foreign_user, process_model_identifier="signals/wait",
        ).id
    waiting_ids = []
    for _ in range(3):
        with tenant_session(tenant_id) as session:
            waiting_ids.append(workflow.start(
                session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/wait",
            ).id)
    with tenant_session(tenant_id) as session:
        emitter = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw",
        )
        assert emitter.status == "complete"
    with tenant_session(tenant_id) as session:
        publication = session.scalar(select(SignalPublicationModel).where(
            SignalPublicationModel.m8f_tenant_id == tenant_id,
        ))
        assert publication is not None
        assert len(list(session.scalars(select(SignalDeliveryModel).where(
            SignalDeliveryModel.m8f_tenant_id == tenant_id,
            SignalDeliveryModel.publication_id == publication.id,
            SignalDeliveryModel.status == "pending",
        )))) == 4
    # A catcher activated after publication must not receive the old occurrence.
    with tenant_session(tenant_id) as session:
        late_id = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/wait",
        ).id
    processed = 0
    for _ in range(4):
        if use_celery:
            count = poll_due_jobs(limit=limit)
        else:
            with tenant_session(tenant_id) as session:
                count = workflow.run_due(session, tenant_id=tenant_id, limit=limit)
        assert 0 < count <= limit
        processed += count
        if processed == 4:
            break
    assert processed == 4
    with tenant_session(tenant_id) as session:
        for instance_id in waiting_ids:
            assert session.get(ProcessInstanceModel, instance_id).status == "complete"
        assert session.get(ProcessInstanceModel, late_id).status in {"waiting", "user_input_required"}
        starts = list(session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == "signals/start",
        )))
        assert len(starts) == 1
        assert starts[0].status == "complete"
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        assert set(session.scalars(select(SignalDeliveryModel.status).where(
            SignalDeliveryModel.m8f_tenant_id == tenant_id,
        ))) == {"delivered"}
    with tenant_session(foreign_tenant) as session:
        assert session.get(ProcessInstanceModel, foreign_id).status == "waiting"
        assert workflow.run_due(session, tenant_id=foreign_tenant) == 0
        assert session.scalar(select(ProcessInstanceModel.id).where(
            ProcessInstanceModel.m8f_tenant_id == foreign_tenant,
            ProcessInstanceModel.process_model_identifier == "signals/start",
        )) is None


def exercise_start_across_published_models():
    tenant_id = new_tenant_id("signal-start-models")
    receiver_models = ("signals/first", "signals/second")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        for model_id, signal_id in zip(receiver_models, ("first_notice", "second_notice"), strict=True):
            publish_model(session, tenant_id, user_id, model_id, signal_model("start", signal_id=signal_id))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw", signal_id="throw_notice"))
    with tenant_session(tenant_id) as session:
        emitter = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw",
        )
        emitter_id = emitter.id

    instances = select(
        ProcessInstanceModel.process_model_identifier, ProcessInstanceModel.id, ProcessInstanceModel.status,
    ).where(
        ProcessInstanceModel.m8f_tenant_id == tenant_id,
        ProcessInstanceModel.process_model_identifier.in_(receiver_models),
    ).order_by(ProcessInstanceModel.process_model_identifier)
    with tenant_session(tenant_id) as session:
        publication = session.scalars(select(SignalPublicationModel).where(
            SignalPublicationModel.m8f_tenant_id == tenant_id,
        )).one()
        assert publication.source_process_instance_id == emitter_id
        assert publication.signal_name == "Notice"
        deliveries = select(SignalDeliveryModel.status, SignalDeliveryModel.process_instance_id).where(
            SignalDeliveryModel.m8f_tenant_id == tenant_id,
            SignalDeliveryModel.publication_id == publication.id,
        )
        assert session.execute(deliveries).all() == [("pending", None), ("pending", None)]
        assert session.execute(instances).all() == []

        assert workflow.run_due(session, tenant_id=tenant_id) == 2
        started = session.execute(instances).all()
        assert [(model_id, status) for model_id, _, status in started] == [
            (model_id, "complete") for model_id in receiver_models
        ]
        assert set(session.execute(deliveries)) == {("delivered", instance_id) for _, instance_id, _ in started}

    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        assert session.execute(instances).all() == started


def exercise_start_with_call_activity():
    """A Signal Start process runs the published process its Call Activity names."""
    tenant_id = new_tenant_id("signal-start-call")
    child = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signals">'
        '<process id="called_child" isExecutable="true"><startEvent id="begin"/>'
        '<sequenceFlow id="begin_finish" sourceRef="begin" targetRef="finish"/><endEvent id="finish"/>'
        '</process></definitions>'
    )
    parent = signal_model("start").replace(
        '<sequenceFlow id="start_end" sourceRef="start" targetRef="end"/>',
        '<sequenceFlow id="start_call" sourceRef="start" targetRef="call"/>'
        '<callActivity id="call" calledElement="called_child"/>'
        '<sequenceFlow id="call_end" sourceRef="call" targetRef="end"/>',
    )
    assert "callActivity" in parent
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/child", child)
        publish_model(session, tenant_id, user_id, "signals/parent", parent)
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw", signal_id="throw_notice"))
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 1
        assert session.execute(select(SignalDeliveryModel.status, SignalDeliveryModel.last_error).where(
            SignalDeliveryModel.m8f_tenant_id == tenant_id,
        )).all() == [("delivered", None)]
        parent = session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == "signals/parent",
        )).one()
        assert parent.status == "complete"
        # The instance keeps a record of the child version it ran.
        called = session.get(ProcessInstanceCalledReleases, (tenant_id, parent.id))
        assert called is not None and called.releases["called_child"]["model_id"] == "signals/child"


def exercise_start_delivery_retry():
    tenant_id = new_tenant_id("signal-start-retry")
    receiver_model = "signals/start"
    failure_message = "Transient signal delivery failure"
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

        @event.listens_for(session, "before_flush")
        def fail_delivery_flush(flushing_session, _flush_context, _instances):
            # The receiver insert has already flushed when the receipt gains its instance ID.
            for row in flushing_session.dirty:
                if isinstance(row, SignalDeliveryModel) and row.id == delivery_id and row.status == "delivered":
                    raise RuntimeError(failure_message)

        assert workflow.run_due(session, tenant_id=tenant_id, now=datetime.now(timezone.utc)) == 1

    with tenant_session(tenant_id) as session:
        delivery = session.scalars(deliveries).one()
        assert delivery.id == delivery_id
        assert delivery.status == "pending"
        assert delivery.attempts == 1
        assert delivery.last_error == failure_message
        assert delivery.process_instance_id is None
        assert delivery.delivered_at is None
        assert session.scalars(instances).all() == []
        retry_at = delivery.retry_at
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)

    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id, now=retry_at - timedelta(microseconds=1)) == 0
        assert session.scalars(instances).all() == []
        assert workflow.run_due(session, tenant_id=tenant_id, now=retry_at) == 1

    with tenant_session(tenant_id) as session:
        delivery = session.scalars(deliveries).one()
        receiver = session.scalars(instances).one()
        assert delivery.id == delivery_id
        assert delivery.status == "delivered"
        assert delivery.attempts == 2
        assert delivery.process_instance_id == receiver.id
        assert receiver.status == "complete"
        assert workflow.run_due(session, tenant_id=tenant_id, now=retry_at + timedelta(seconds=1)) == 0
        assert session.scalars(instances).one().id == receiver.id


def exercise_start_lifecycle(status):
    tenant_id = new_tenant_id("signal-start-lifecycle")
    receiver_model = "signals/start"
    throw_model = "signals/throw"
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        model = publish_model(session, tenant_id, user_id, receiver_model, signal_model("start"))
        release = versions.release(session, model, model.latest_version)
        release_reference = versions.definition_reference(release)
        publish_model(session, tenant_id, user_id, throw_model, signal_model("throw"))
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=throw_model)

    instances = select(ProcessInstanceModel).where(
        ProcessInstanceModel.m8f_tenant_id == tenant_id,
        ProcessInstanceModel.process_model_identifier == receiver_model,
    )
    deliveries = select(SignalDeliveryModel).where(SignalDeliveryModel.m8f_tenant_id == tenant_id)
    with tenant_session(tenant_id) as session:
        delivery = session.scalars(deliveries).one()
        assert delivery.status == "pending"
        assert delivery.process_instance_id is None
        assert session.scalars(instances).all() == []
        delivery_id = delivery.id

        model = versioned.for_write(session, tenant_id, receiver_model)
        if status == "deleted":
            versioned.delete_model(session, model)
        else:
            versioned.set_status(session, model, status, user_id=user_id, username="editor")
        # Exercise the beta 9 registry refresh with an inactive catalog release.
        session.get(SignalRegistryStateModel, tenant_id).version = 1
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 1
        receiver = session.scalars(instances).one()
        assert receiver.status == "complete"
        assert receiver.bpmn_process_definition.bpmn_version_control_identifier == release_reference
        receiver_id = receiver.id
        delivery = session.scalars(deliveries).one()
        assert (delivery.id, delivery.status, delivery.process_instance_id) == (delivery_id, "delivered", receiver_id)

    with tenant_session(tenant_id) as session:
        emitter = workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=throw_model)
        later_emitter_id = emitter.id
        assert session.get(SignalRegistryStateModel, tenant_id).version == 2
    with tenant_session(tenant_id) as session:
        later_publication = session.scalars(select(SignalPublicationModel).where(
            SignalPublicationModel.m8f_tenant_id == tenant_id,
            SignalPublicationModel.source_process_instance_id == later_emitter_id,
        )).one()
        assert later_publication.signal_name == "Notice"
        assert session.scalars(deliveries).one().id == delivery_id
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        assert session.scalars(instances).one().id == receiver_id
    if status != "deleted":
        with tenant_session(tenant_id) as session:
            model = versioned.for_write(session, tenant_id, receiver_model)
            versioned.set_status(session, model, "published", user_id=user_id, username="editor")
        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=throw_model)
        with tenant_session(tenant_id) as session:
            assert workflow.run_due(session, tenant_id=tenant_id) == 1
            assert len(session.scalars(instances).all()) == 2


def exercise_catalog_signal_upgrade(migrate):
    """Simulate catalog releases and subscriptions imported before host lifecycle control."""
    tenant_ids = [new_tenant_id("signal-upgrade"), new_tenant_id("signal-upgrade")]
    published_model = "signals/published"
    inactive = {"signals/paused": "paused", "signals/draft": "draft", "signals/deleted": "deleted"}
    receivers = {published_model, *inactive}
    users = {}
    captured = {}
    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            users[tenant_id] = user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
            model = versioned.create(
                session, tenant_id, published_model, name="Two signal starts", primary="first.bpmn",
                files={"first.bpmn": signal_model("start").encode(), "second.bpmn": signal_model("start").encode()},
            )
            versioned.publish(session, model, user_id=user_id, username="editor")
            for model_id in inactive:
                publish_model(session, tenant_id, user_id, model_id, signal_model("start"))
            publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))

        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
        with tenant_session(tenant_id) as session:
            captured[tenant_id] = set(session.scalars(select(SignalDeliveryModel.id).where(
                SignalDeliveryModel.m8f_tenant_id == tenant_id, SignalDeliveryModel.status == "pending",
            )))
            assert len(captured[tenant_id]) == 5
            for model_id, status in inactive.items():
                model = versioned.for_write(session, tenant_id, model_id)
                if status == "deleted":
                    versioned.delete_model(session, model)
                else:
                    versioned.set_status(session, model, status, user_id=user_id, username="editor")
            model = versioned.for_write(session, tenant_id, published_model)
            versioned.write_file(model, "first.bpmn", signal_model("start", signal_id="new_notice").encode())
            versioned.publish(session, model, user_id=user_id, username="editor")
            # The earlier host only controlled timer eligibility. Core kept the
            # last imported start active, even if the catalog was inactive.
            for subscription in session.scalars(select(SignalSubscriptionModel).where(
                SignalSubscriptionModel.m8f_tenant_id == tenant_id, SignalSubscriptionModel.kind == "start",
            )):
                subscription.active = subscription.process_model_identifier in inactive
            for definition in session.scalars(select(BpmnProcessDefinitionModel).where(
                BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            )):
                definition.properties_json = {
                    key: value for key, value in definition.properties_json.items() if key != "__m8f_managed_signal_starts"
                }
                if tenant_id == tenant_ids[1] and definition.process_model_identifier == published_model:
                    # The release reference still identifies the current files if their digests differ.
                    definition.process_xml_digest = f"legacy-digest-{definition.id}"
            # Exercise both registry states: upgraded from beta 6 and already on beta 9.
            session.get(SignalRegistryStateModel, tenant_id).version = 1 if tenant_id == tenant_ids[0] else 2

    migrate()

    for tenant_id in tenant_ids:
        with tenant_session(tenant_id) as session:
            active = session.scalars(select(SignalSubscriptionModel).where(
                SignalSubscriptionModel.m8f_tenant_id == tenant_id,
                SignalSubscriptionModel.kind == "start", SignalSubscriptionModel.active.is_(True),
            )).all()
            assert [row.process_model_identifier for row in active] == [published_model, published_model]
            assert all(
                session.get(BpmnProcessDefinitionModel, row.definition_id).bpmn_version_control_identifier.endswith(":2")
                for row in active
            )
            assert set(session.scalars(select(SignalDeliveryModel.id).where(
                SignalDeliveryModel.m8f_tenant_id == tenant_id, SignalDeliveryModel.status == "pending",
            ))) == captured[tenant_id]
            assert workflow.run_due(session, tenant_id=tenant_id) == 5

        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=users[tenant_id], process_model_identifier="signals/throw")
        with tenant_session(tenant_id) as session:
            assert workflow.run_due(session, tenant_id=tenant_id) == 2
            instances = session.scalars(select(ProcessInstanceModel).where(
                ProcessInstanceModel.m8f_tenant_id == tenant_id,
                ProcessInstanceModel.process_model_identifier.in_(receivers),
            )).all()
            assert len(instances) == 7
            assert all(row.status == "complete" for row in instances)
            for model_id in inactive:
                assert sum(row.process_model_identifier == model_id for row in instances) == 1
            assert sum(row.process_model_identifier == published_model for row in instances) == 4
            assert sorted(
                row.bpmn_process_definition.bpmn_version_control_identifier.rsplit(":", 1)[-1]
                for row in instances if row.process_model_identifier == published_model
            ) == ["1", "1", "2", "2"]
            deliveries = session.scalars(select(SignalDeliveryModel).where(
                SignalDeliveryModel.m8f_tenant_id == tenant_id,
            )).all()
            assert len(deliveries) == 7
            assert captured[tenant_id] <= {row.id for row in deliveries}
            assert {row.status for row in deliveries} == {"delivered"}
            assert workflow.run_due(session, tenant_id=tenant_id) == 0


def exercise_unresolved_catalog_signal_upgrade(migrate, caplog):
    model_id = "signals/published"
    unresolved_tenant = new_tenant_id("unresolved-signals")
    valid_tenant = new_tenant_id("valid-signals")
    original = {}
    current_definition = {}
    for tenant_id in (unresolved_tenant, valid_tenant):
        with tenant_session(tenant_id) as session:
            user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
            model = publish_model(session, tenant_id, user_id, model_id, signal_model("start"))
            versioned.write_file(model, "signal.bpmn", signal_model("start", signal="NewNotice").encode())
            versioned.publish(session, model, user_id=user_id, username="editor")
            release = versions.release(session, model, model.latest_version)
            definitions = session.scalars(select(BpmnProcessDefinitionModel).where(
                BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            )).all()
            current_definition[tenant_id] = next(
                row.id for row in definitions
                if row.process_xml_digest == versions.definition_digest(release, "signal.bpmn")
            )
            for definition in definitions:
                definition.properties_json = {
                    key: value for key, value in definition.properties_json.items()
                    if key != "__m8f_managed_signal_starts"
                }
                if tenant_id == unresolved_tenant:
                    definition.process_xml_digest = f"unresolved-{definition.id}"
                    definition.bpmn_version_control_identifier = None
            subscriptions = session.scalars(select(SignalSubscriptionModel).where(
                SignalSubscriptionModel.m8f_tenant_id == tenant_id,
                SignalSubscriptionModel.kind == "start",
            )).all()
            assert len(subscriptions) == 2
            # Keep only the older definition active, as an earlier host might have done.
            for row in subscriptions:
                row.active = row.definition_id != current_definition[tenant_id]
            original[tenant_id] = {row.id: row.active for row in subscriptions}

    migrate()

    assert "cannot resolve definitions for published release" in caplog.text
    assert unresolved_tenant in caplog.text
    assert model_id in caplog.text
    for tenant_id in (unresolved_tenant, valid_tenant):
        with tenant_session(tenant_id) as session:
            subscriptions = session.scalars(select(SignalSubscriptionModel).where(
                SignalSubscriptionModel.m8f_tenant_id == tenant_id,
                SignalSubscriptionModel.kind == "start",
            )).all()
            assert {row.id for row in subscriptions} == set(original[tenant_id])
            if tenant_id == unresolved_tenant:
                assert {row.id: row.active for row in subscriptions} == original[tenant_id]
            else:
                assert {row.definition_id for row in subscriptions if row.active} == {
                    current_definition[tenant_id],
                }
            assert all(
                session.get(BpmnProcessDefinitionModel, row.definition_id).properties_json["__m8f_managed_signal_starts"]
                for row in subscriptions
            )


def exercise_multifile_start_release():
    tenant_id = new_tenant_id("signal-start-release")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        model = versioned.create(
            session, tenant_id, "signals/start", name="Two signal starts", primary="first.bpmn",
            files={"first.bpmn": signal_model("start").encode(), "second.bpmn": signal_model("start").encode()},
        )
        versioned.publish(session, model, user_id=user_id, username="editor")
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
    # Captured deliveries retain their release, even if it is replaced before polling.
    with tenant_session(tenant_id) as session:
        model = versioned.for_write(session, tenant_id, "signals/start")
        versioned.write_file(model, "first.bpmn", signal_model("start", signal="NewNotice").encode())
        versioned.remove_file(model, "second.bpmn")
        versioned.publish(session, model, user_id=user_id, username="editor")
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 2
        started = list(session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == "signals/start",
        )))
        assert len(started) == 2
        assert all(instance.bpmn_process_definition.bpmn_version_control_identifier.endswith(":1") for instance in started)
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        model = versioned.for_write(session, tenant_id, "signals/throw")
        versioned.write_file(model, "signal.bpmn", signal_model("throw", signal="NewNotice").encode())
        versioned.publish(session, model, user_id=user_id, username="editor")
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 1
        assert workflow.run_due(session, tenant_id=tenant_id) == 0


def exercise_multifile_start_timer_reconciliation(definition_metadata):
    tenant_id = new_tenant_id("signal-timer-reconciliation")
    model_id = "signals/timer-and-signal"
    timer_file = FIXTURES / "timer_start" / "row05-timer-plus-manual-start.bpmn"
    timer_schedule = select(SchedulerJobModel.id, SchedulerJobModel.run_at).where(
        SchedulerJobModel.m8f_tenant_id == tenant_id,
        SchedulerJobModel.job_type == "timer_start",
    )

    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        model = versioned.create(
            session, tenant_id, model_id, name="Timer and signal starts", primary="timer.bpmn",
            files={"timer.bpmn": timer_file.read_bytes(), "signal.bpmn": signal_model("start").encode()},
        )
        versioned.publish(session, model, user_id=user_id, username=f"editor-{tenant_id}")
        release = versions.release(session, model, model.latest_version)
        signal_digest = versions.definition_digest(release, "signal.bpmn")
        deployed = session.scalars(select(BpmnProcessDefinitionModel).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.process_xml_digest.in_([
                versions.definition_digest(release, "timer.bpmn"), signal_digest,
            ]),
        )).all()
        assert len(deployed) == 2
        signal_definition = next(row for row in deployed if row.process_xml_digest == signal_digest)
        signal_definition_id = signal_definition.id
        if definition_metadata == "partial_digest_mismatch":
            signal_definition.process_xml_digest = f"old-digest-{signal_definition_id}"
        if definition_metadata in {"digest_mismatch", "unresolved"}:
            for row in deployed:
                row.process_xml_digest = f"old-digest-{row.id}"
                if definition_metadata == "unresolved":
                    row.bpmn_version_control_identifier = None
        original_timer = session.execute(timer_schedule).one()
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
        versioned.remove_file(model, "signal.bpmn")

    with Flask(__name__).app_context(), tenant_session(tenant_id) as session:
        result = reconcile_published_timer_start_models(session, tenant_id=tenant_id, user_id=user_id, apply=True)
        if definition_metadata == "unresolved":
            assert result.reconciled == []
            assert result.failures == {model_id: "Could not resolve the published BPMN definitions for Signal Starts."}
        else:
            assert result.reconciled == [model_id]
            assert result.failures == {}
        assert session.execute(timer_schedule).one() == original_timer
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")

    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 1
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        started = session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == model_id,
        )).one()
        assert started.bpmn_process_definition_id == signal_definition_id
        if definition_metadata != "unresolved":
            assert session.execute(timer_schedule).one() == original_timer
        # The next scheduler test can poll every active tenant in the shared database.
        model = versioned.for_write(session, tenant_id, model_id)
        versioned.set_status(session, model, "paused", user_id=user_id, username=f"editor-{tenant_id}")
        assert session.execute(timer_schedule).one_or_none() is None


def exercise_single_file_signal_start_legacy_fallback():
    tenant_id = new_tenant_id("signal-start-legacy-fallback")
    model_id = "signals/start"
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        model = publish_model(session, tenant_id, user_id, model_id, signal_model("start"))
        release = versions.release(session, model, model.latest_version)
        legacy = session.scalars(select(BpmnProcessDefinitionModel).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.process_xml_digest == versions.definition_digest(release, "signal.bpmn"),
        )).one()
        legacy_id = legacy.id
        legacy.process_xml_digest = f"old-digest-{legacy_id}"
        legacy.bpmn_version_control_type = None
        legacy.bpmn_version_control_identifier = None
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))

    with tenant_session(tenant_id) as session:
        workflow.reconcile_process_model_timer_starts(
            session, tenant_id=tenant_id, process_model_identifier=model_id, user_id=user_id,
            status="published", active_definition_id=legacy_id,
        )
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")

    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 1
        started = session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == model_id,
        )).one()
        assert started.bpmn_process_definition_id == legacy_id
