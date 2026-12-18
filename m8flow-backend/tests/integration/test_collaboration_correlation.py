# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Correlated collaboration save, publication and delivery under PostgreSQL RLS."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest
from lxml import etree
from m8flow_core.models import ProcessInstanceModel
from sqlalchemy import select

from .support import new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")
SOURCE = (Path(__file__).resolve().parents[1] / "fixtures/correlated-collaboration.bpmn").read_bytes()
MODEL = "orders/correlated"
ROUTE = "/v1.0/m8flow/messages/correlate"
BPMN = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
PAYLOAD = {"order": {"id": 17, "region": "west"}}


def receiver_source(kind, interrupting=True):
    if kind == "catch":
        return SOURCE

    root = etree.fromstring(SOURCE)
    receiver = root.find(BPMN + "process[@id='Receiver']")
    receive = receiver.find(BPMN + "intermediateCatchEvent[@id='Receive']")
    first = receiver.find(BPMN + "sequenceFlow[@id='R1']")
    second = receiver.find(BPMN + "sequenceFlow[@id='R2']")
    if kind == "participant-start":
        receive.tag = BPMN + "startEvent"
        receiver.remove(receiver.find(BPMN + "startEvent[@id='ReceiverStart']"))
        receiver.remove(first)
    else:
        first.set("targetRef", "Work")
        etree.SubElement(receiver, BPMN + "userTask", id="Work")
        etree.SubElement(receiver, BPMN + "sequenceFlow", id="WorkEnd", sourceRef="Work", targetRef="ReceiverEnd")
        if kind == "boundary":
            receive.tag = BPMN + "boundaryEvent"
            receive.set("attachedToRef", "Work")
            receive.set("cancelActivity", str(interrupting).lower())
        else:
            handler = etree.SubElement(receiver, BPMN + "subProcess", id="Handler", triggeredByEvent="true")
            receive.tag = BPMN + "startEvent"
            receive.set("isInterrupting", str(interrupting).lower())
            handler.append(receive)
            handler.append(second)
            second.set("targetRef", "Handled")
            etree.SubElement(handler, BPMN + "endEvent", id="Handled")
    return etree.tostring(root)


def provision(tenant, source=SOURCE):
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.catalog import versioned

    with tenant_session(tenant) as session:
        editor = provision_member(session, tenant_id=tenant, role="editor")
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        model = versioned.create(session, tenant, MODEL, name="Correlated orders", files={"orders.bpmn": source})
        versioned.publish(session, model, user_id=editor.id, username=editor.username)
        return editor.id, admin.id, encode_auth_token(user=editor), encode_auth_token(user=admin)


def start(tenant, user, *, process="Receiver", group="group", order=17):
    from m8flow_backend import workflow

    with tenant_session(tenant) as session:
        return workflow.start(
            session, tenant_id=tenant, user_id=user, process_model_identifier=MODEL,
            bpmn_process_id=process, collaboration_correlation_key=group,
            submission_metadata={"order_id": order, "region": "west"},
        ).id


def assert_received_payload(session, tenant, instance_id):
    from m8flow_backend import workflow

    detail = workflow.get_instance_detail_for_designer(session, tenant_id=tenant, process_instance_id=instance_id)
    completed = [task for task in detail["tasks"] if task["state"] == "COMPLETED"]
    assert any(
        workflow.get_instance_task_for_designer(
            session, tenant_id=tenant, process_instance_id=instance_id, task_guid=task["guid"],
        )["data"].get("received") == PAYLOAD
        for task in completed
    )


@pytest.mark.parametrize("delivery", ["internal", "external-group", "external-instance"])
@pytest.mark.parametrize("kind,interrupting", [
    pytest.param("catch", True, id="intermediate-catch"),
    pytest.param("boundary", True, id="interrupting-boundary"),
    pytest.param("boundary", False, id="non-interrupting-boundary"),
    pytest.param("event-subprocess", True, id="interrupting-event-subprocess"),
    pytest.param("event-subprocess", False, id="non-interrupting-event-subprocess"),
])
def test_save_publish_and_route_to_correct_instance_under_rls(delivery, kind, interrupting):
    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant, other = new_tenant_id("correlation"), new_tenant_id("correlation-other")
    source = receiver_source(kind, interrupting)
    editor, _, editor_token, admin_token = provision(tenant, source)
    other_editor, _, _, _ = provision(other, source)
    target = start(tenant, editor)
    different_property = start(tenant, editor, order=18)
    different_group = start(tenant, editor, group="other")
    foreign = start(other, other_editor)
    if delivery == "internal":
        start(tenant, editor, process="Sender")
        with tenant_session(tenant) as session:
            assert workflow.run_due(session, tenant_id=tenant, now=datetime.now(UTC)) == 1
    else:
        unscoped = {"messageName": "Order received", "deliveryId": "order-17", "payload": PAYLOAD}
        selector = {"collaborationCorrelationKey": "group"} if delivery == "external-group" else {"processInstanceId": target}
        body = {**unscoped, **selector}
        with create_app().test_client() as client:
            client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
            assert client.post(ROUTE, headers={"Authorization": f"Bearer {editor_token}"}, json=body).status_code == 403
            headers = {"Authorization": f"Bearer {admin_token}"}
            assert client.post(ROUTE, headers=headers, json=unscoped).status_code == 404
            conflicting = {**unscoped, "collaborationCorrelationKey": "group", "processInstanceId": different_group}
            assert client.post(ROUTE, headers=headers, json=conflicting).status_code == 404
            response = client.post(ROUTE, headers=headers, json=body)
            assert response.status_code == 200, response.text
            assert response.json()["processInstanceId"] == target
            assert client.post(ROUTE, headers=headers, json=body).json() == response.json()
            assert client.post(ROUTE, headers=headers, json={**body, "collaborationCorrelationKey": "other"}).status_code == 409
            assert client.post(ROUTE, headers=headers, json={**unscoped, "deliveryId": "mismatch", "processInstanceId": different_property}).status_code == 404
    waiting_status = "waiting" if kind == "catch" else "user_input_required"
    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, target).status == ("complete" if interrupting else waiting_status)
        assert session.get(ProcessInstanceModel, different_property).status == waiting_status
        assert session.get(ProcessInstanceModel, different_group).status == waiting_status
        assert foreign not in session.scalars(select(ProcessInstanceModel.id)).all()
        assert_received_payload(session, tenant, target)
    with tenant_session(other) as session:
        assert session.get(ProcessInstanceModel, foreign).status == waiting_status


def test_only_internal_message_delivery_starts_a_participant():
    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant = new_tenant_id("correlation-start")
    editor, _, _, admin_token = provision(tenant, receiver_source("participant-start"))
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        response = client.post(ROUTE, headers={"Authorization": f"Bearer {admin_token}"}, json={
            "messageName": "Order received", "deliveryId": "external-start", "payload": PAYLOAD,
            "collaborationCorrelationKey": "group",
        })
        assert response.status_code == 404, response.text
    with tenant_session(tenant) as session:
        assert not session.scalars(select(ProcessInstanceModel)).all()

    sender = start(tenant, editor, process="Sender")
    with tenant_session(tenant) as session:
        assert workflow.run_due(session, tenant_id=tenant, now=datetime.now(UTC)) == 1
        receiver = session.scalars(select(ProcessInstanceModel).where(ProcessInstanceModel.id != sender)).one()
        assert receiver.collaboration_correlation_key == "group"
        assert receiver.status == "complete"
        assert_received_payload(session, tenant, receiver.id)


def test_competing_postgres_deliveries_consume_one_wait():
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    tenant = new_tenant_id("correlation-concurrent")
    editor, admin, _, _ = provision(tenant)
    target = start(tenant, editor)
    barrier = Barrier(2)

    def deliver(delivery_id):
        barrier.wait(timeout=20)
        try:
            with tenant_session(tenant) as session:
                receipt = workflow.correlate_message(
                    session, tenant_id=tenant, user_id=admin, message_name="Order received",
                    delivery_id=delivery_id, payload={"order": {"id": 17, "region": "west"}},
                    collaboration_correlation_key="group",
                )
                return receipt.process_instance_id
        except ApiError as exc:
            assert exc.status_code == 404
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(deliver, f"delivery-{i}") for i in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert results.count(target) == 1
    assert results.count(None) == 1
