"""Broadcast acceptance scenarios shared by SQLite and PostgreSQL/RLS tests."""

import time
from datetime import datetime, timezone

from sqlalchemy import select

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.scheduler_job import SchedulerJobModel
from m8flow_core.models.signals import SignalDeliveryModel, SignalPublicationModel

from m8flow_backend import workflow
from m8flow_backend.catalog import versioned

from .support import FIXTURES, new_tenant_id, provision_member, tenant_session


def signal_model(kind: str, *, signal: str = "Notice") -> str:
    def flow(source, target):
        return f'<sequenceFlow id="{source}_{target}" sourceRef="{source}" targetRef="{target}"/>'

    event = '<signalEventDefinition signalRef="notice"/>'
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
        f'<signal id="notice" name="{signal}"/><signal id="other_notice" name="Other"/>'
        '<process id="process" isExecutable="true">'
        + body + '</process></definitions>'
    )


def publish_model(session, tenant_id, user_id, model_id, xml):
    model = versioned.create(
        session, tenant_id, model_id, files={"signal.bpmn": xml.encode()}, name=model_id, primary="signal.bpmn",
    )
    versioned.publish(session, model, user_id=user_id, username=f"editor-{tenant_id}")
    return model


def exercise_saturated_scheduler(*, limit, use_celery=False):
    """Both queues advance on repeated polls with more due jobs than the limit."""
    tenant_id = new_tenant_id("busy-signals")
    timer_ids = []
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/wait", signal_model("catch"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
        publish_model(session, tenant_id, user_id, "signals/timer", (
            FIXTURES / "timer_then_approval.bpmn"
        ).read_text(encoding="utf-8"))
    for _ in range(3 * max(2, limit)):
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

    for poll in range(2):
        with tenant_session(tenant_id) as session:
            listener_id = workflow.start(
                session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/wait",
            ).id
        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
        if use_celery:
            from m8flow_backend.scheduler import poll_due_jobs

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


def exercise_broadcast(*, throw_kind="throw", catch_kind="catch", use_celery=False, limit=100):
    tenant_id = new_tenant_id("broadcast")
    foreign_tenant = new_tenant_id("foreign-broadcast")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/wait", signal_model(catch_kind))
        publish_model(session, tenant_id, user_id, "signals/start", signal_model("start"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model(throw_kind))
    with tenant_session(foreign_tenant) as session:
        foreign_user = provision_member(session, tenant_id=foreign_tenant, role="editor").id
        publish_model(session, foreign_tenant, foreign_user, "signals/wait", signal_model("catch"))
        publish_model(session, foreign_tenant, foreign_user, "signals/start", signal_model("start"))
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
            from m8flow_backend.scheduler import poll_due_jobs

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


def exercise_start_lifecycle(status):
    tenant_id = new_tenant_id("signal-start-lifecycle")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        publish_model(session, tenant_id, user_id, "signals/start", signal_model("start"))
        publish_model(session, tenant_id, user_id, "signals/throw", signal_model("throw"))
    with tenant_session(tenant_id) as session:
        model = versioned.for_write(session, tenant_id, "signals/start")
        if status == "deleted":
            versioned.delete_model(session, model)
        else:
            versioned.set_status(session, model, status, user_id=user_id, username="editor")
    with tenant_session(tenant_id) as session:
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
    with tenant_session(tenant_id) as session:
        assert workflow.run_due(session, tenant_id=tenant_id) == 0
        assert session.scalar(select(ProcessInstanceModel.id).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == "signals/start",
        )) is None
    if status != "deleted":
        with tenant_session(tenant_id) as session:
            model = versioned.for_write(session, tenant_id, "signals/start")
            versioned.set_status(session, model, "published", user_id=user_id, username="editor")
        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="signals/throw")
        with tenant_session(tenant_id) as session:
            assert workflow.run_due(session, tenant_id=tenant_id) == 1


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
