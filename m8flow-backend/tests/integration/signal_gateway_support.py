# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal races through host catalog and workflow APIs."""

import json
from datetime import UTC, datetime

from sqlalchemy import select

from m8flow_core.models.process_instance import (
    WORKFLOW_STATE_JSON_DATA_KEY,
    ProcessInstanceModel,
)
from m8flow_core.models.scheduler_job import SchedulerJobModel
from m8flow_core.models import JsonDataModel, SignalDeliveryModel, SignalPublicationModel, SignalSubscriptionModel

from m8flow_backend import catalog, scheduler, workflow
from m8flow_backend.catalog import versioned

from .support import FIXTURES, new_tenant_id, provision_member, tenant_session

MODEL = "events/signal-gateway"
MESSAGE_MODEL = "events/signal-message-gateway"


def start_gateway(*, legacy=False):
    tenant_id = new_tenant_id("signal-gateway")
    xml = (FIXTURES / "signal_timer_gateway.bpmn").read_text(encoding="utf-8")
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        user_id = user.id
        if legacy:
            catalog.save(
                session, tenant_id=tenant_id, user_id=user_id, path=MODEL, xml=xml
            )
        else:
            model = versioned.create(
                session,
                tenant_id,
                MODEL,
                name="Signal gateway",
                files={"race.bpmn": xml.encode()},
            )
            versioned.publish(session, model, user_id=user_id, username=user.username)
            assert model.status == "published"
    with tenant_session(tenant_id) as session:
        instance = workflow.start(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            process_model_identifier=MODEL,
        )
        instance_id = instance.id
        assert (
            session.scalar(
                select(SchedulerJobModel).where(
                    SchedulerJobModel.process_instance_id == instance_id,
                )
            )
            is not None
        )
    return tenant_id, user_id, instance_id


def pending(tenant_id, user_id):
    with tenant_session(tenant_id) as session:
        return {
            task.task_name.removesuffix(" [child]"): task.id
            for task in workflow.list_pending_tasks(
                session, tenant_id=tenant_id, user_id=user_id
            )
        }


def complete(tenant_id, user_id, work_item_id):
    with tenant_session(tenant_id) as session:
        workflow.claim(
            session, tenant_id=tenant_id, user_id=user_id, work_item_id=work_item_id
        )
    with tenant_session(tenant_id) as session:
        workflow.complete(
            session, tenant_id=tenant_id, user_id=user_id, work_item_id=work_item_id
        )


def make_timer_due(tenant_id, instance_id):
    with tenant_session(tenant_id) as session:
        instance = session.get(ProcessInstanceModel, instance_id)
        # Advance the stored timer deterministically without sleeping.
        job = session.scalar(
            select(SchedulerJobModel).where(
                SchedulerJobModel.process_instance_id == instance_id,
            )
        )
        process = instance.bpmn_process
        row = session.get(JsonDataModel, (tenant_id, process.json_data_hash))
        payload = dict(row.data)
        state = json.loads(payload[WORKFLOW_STATE_JSON_DATA_KEY])
        timer_guid = job.payload_json["timer_tasks"][0]["task_guid"]
        state["tasks"][timer_guid]["internal_data"]["event_value"] = (
            "2000-01-01T00:00:00+00:00"
        )
        payload[WORKFLOW_STATE_JSON_DATA_KEY] = json.dumps(state)
        process.json_data_hash = JsonDataModel.create_or_update_from_payload(
            session, tenant_id, payload
        )
        job.run_at = datetime(2000, 1, 1, tzinfo=UTC)


def exercise_gateway(runtime, winner):
    tenant_id, user_id, instance_id = runtime
    assert set(pending(tenant_id, user_id)) == {"emit"}
    emitter = pending(tenant_id, user_id)["emit"]
    if winner == "timer":
        make_timer_due(tenant_id, instance_id)
        assert scheduler.poll_due_jobs() == 1
        assert set(pending(tenant_id, user_id)) == {"emit", "timer_won"}
    complete(tenant_id, user_id, emitter)
    expected = f"{winner}_won"
    assert set(pending(tenant_id, user_id)) == {expected}
    assert scheduler.poll_due_jobs() == 0
    with tenant_session(tenant_id) as session:
        assert (
            session.scalar(
                select(SchedulerJobModel).where(
                    SchedulerJobModel.process_instance_id == instance_id,
                )
            )
            is None
        )
        assert (
            session.scalar(
                select(SignalSubscriptionModel).where(
                    SignalSubscriptionModel.process_instance_id == instance_id,
                    SignalSubscriptionModel.active.is_(True),
                )
            )
            is None
        )
    return expected


def start_message_gateway():
    tenant_id = new_tenant_id("signal-message-gateway")
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        user_id = user.id
        model = versioned.create(
            session, tenant_id, MESSAGE_MODEL, name="Signal message gateway",
            files={"race.bpmn": (FIXTURES / "signal_message_gateway.bpmn").read_bytes()},
        )
        versioned.publish(session, model, user_id=user_id, username=user.username)
    with tenant_session(tenant_id) as session:
        receiver = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id,
            process_model_identifier=MESSAGE_MODEL, bpmn_process_id="receiver",
            collaboration_correlation_key="race",
        )
        receiver_id = receiver.id
    with tenant_session(tenant_id) as session:
        workflow.start(
            session, tenant_id=tenant_id, user_id=user_id,
            process_model_identifier=MESSAGE_MODEL, bpmn_process_id="sender",
            collaboration_correlation_key="race",
        )
    runtime = tenant_id, user_id, receiver_id
    assert_message_gateway_waiting(runtime)
    return runtime


def assert_message_gateway_waiting(runtime):
    tenant_id, user_id, receiver_id = runtime
    assert set(pending(tenant_id, user_id)) == {"emit_signal", "emit_message"}
    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, receiver_id).status == "waiting"
        assert session.scalar(select(SignalSubscriptionModel).where(
            SignalSubscriptionModel.process_instance_id == receiver_id,
            SignalSubscriptionModel.active.is_(True),
        )) is not None


def emit_gateway_event(runtime, event):
    tenant_id, user_id, _ = runtime
    complete(tenant_id, user_id, pending(tenant_id, user_id)[f"emit_{event}"])
    # The host scheduler consumes both modeled messages and durable signal deliveries.
    processed = scheduler.poll_due_jobs()
    if event == "message":
        assert processed == 1
        with tenant_session(tenant_id) as session:
            assert session.scalar(select(SchedulerJobModel).where(
                SchedulerJobModel.m8f_tenant_id == tenant_id,
                SchedulerJobModel.job_type == "collaboration_message",
            )) is None
    if event == "signal":
        with tenant_session(tenant_id) as session:
            publication = session.scalar(select(SignalPublicationModel).where(
                SignalPublicationModel.m8f_tenant_id == tenant_id,
                SignalPublicationModel.signal_name == "Notice",
            ))
            assert publication is not None
            statuses = list(session.scalars(select(SignalDeliveryModel.status).where(
                SignalDeliveryModel.m8f_tenant_id == tenant_id,
                SignalDeliveryModel.publication_id == publication.id,
            )))
            assert processed == len(statuses)
            return statuses


def exercise_message_gateway(runtime, winner):
    tenant_id, user_id, receiver_id = runtime
    loser = "signal" if winner == "message" else "message"
    expected = f"{winner}_won"
    deliveries = emit_gateway_event(runtime, winner)
    if winner == "signal":
        assert deliveries == ["delivered"]
    assert set(pending(tenant_id, user_id)) == {expected, f"emit_{loser}"}
    with tenant_session(tenant_id) as session:
        assert session.scalar(select(SignalSubscriptionModel).where(
            SignalSubscriptionModel.process_instance_id == receiver_id,
            SignalSubscriptionModel.active.is_(True),
        )) is None

    # Throw the losing event after the winning branch was persisted, in new sessions.
    deliveries = emit_gateway_event(runtime, loser)
    if loser == "signal":
        assert deliveries == []
    assert set(pending(tenant_id, user_id)) == {expected}
    assert scheduler.poll_due_jobs() == 0
    complete(tenant_id, user_id, pending(tenant_id, user_id)[expected])
    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, receiver_id).status == "complete"
    assert pending(tenant_id, user_id) == {}


def exercise_signal_tenant_isolation():
    tenant_a = start_message_gateway()
    tenant_b = start_message_gateway()
    assert emit_gateway_event(tenant_b, "signal") == ["delivered"]
    assert set(pending(*tenant_b[:2])) == {"emit_message", "signal_won"}
    with tenant_session(tenant_a[0]) as session:
        assert workflow.run_due(session, tenant_id=tenant_a[0]) == 0
    assert_message_gateway_waiting(tenant_a)
    assert emit_gateway_event(tenant_a, "signal") == ["delivered"]
    assert set(pending(*tenant_a[:2])) == {"emit_message", "signal_won"}
