# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

"""Receive-task HTTP delivery using the real core wheel and PostgreSQL RLS."""

from pathlib import Path

import pytest
from sqlalchemy import delete, select

from m8flow_backend.catalog import _core_delivers_receive_task_messages

from .support import new_tenant_id, provision_member, save_model, tenant_session

pytestmark = [
    pytest.mark.usefixtures("host_db"),
    pytest.mark.skipif(not _core_delivers_receive_task_messages(), reason="requires receive-task core release"),
]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "receive_tasks"
ROUTE = "/v1.0/m8flow/messages/correlate"


@pytest.mark.parametrize("correlated", [False, True], ids=["simple", "correlated"])
def test_receive_task_http_delivery_preserves_rbac_and_tenant_isolation(correlated):
    from m8flow_core.models import GroupModel, PrincipalModel, ProcessInstanceModel

    from m8flow_backend import identity, workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    sample = "row47-receive-task-correlation.bpmn" if correlated else "row47b-receive-task-simple.bpmn"
    source = (FIXTURES / sample).read_text(encoding="utf-8")
    tenant, other_tenant = new_tenant_id("receive"), new_tenant_id("other-receive")
    model = "payments/receive"

    def prepare(tenant_id):
        with tenant_session(tenant_id) as session:
            editor = provision_member(session, tenant_id=tenant_id, role="editor")
            denied = provision_member(session, tenant_id=tenant_id, role="submitter")
            principal = session.scalar(select(PrincipalModel).join(GroupModel).where(
                GroupModel.identifier == f"{tenant_id}:editor",
            ))
            # Explicit permission allows this integration user; no admin role is needed.
            identity.grant(
                session, principal=principal, uri="/m8flow/messages/correlate", permission="execute",
                command="message.correlate",
            )
            save_model(session, tenant_id=tenant_id, user_id=editor.id, path=model, fixture="", xml=source)
            return editor.id, encode_auth_token(user=editor), encode_auth_token(user=denied)

    editor_id, token, denied_token = prepare(tenant)
    other_editor_id, other_token, _ = prepare(other_tenant)

    def start(tenant_id, user_id, order):
        with tenant_session(tenant_id) as session:
            instance = workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=model)
            instance_id = instance.id
        if correlated:
            with tenant_session(tenant_id) as session:
                item = next(item for item in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
                            if item.process_instance_id == instance_id)
                workflow.claim(session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id)
                workflow.complete(session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id, task_payload={"order_id": order})
        with tenant_session(tenant_id) as session:
            assert session.get(ProcessInstanceModel, instance_id).status == "waiting"
        return instance_id

    first = start(tenant, editor_id, 501)
    target = start(tenant, editor_id, 502) if correlated else first
    other = start(other_tenant, other_editor_id, 502)
    body = {
        "messageName": "row47 Payment received" if correlated else "row47b Payment received",
        "deliveryId": "payment", "payload": {"payment": {"orderId": 502, "amount": 300}},
    }
    headers = {"Authorization": f"Bearer {token}"}
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
        assert client.get("/v1.0/tasks", headers=headers).status_code == 200
        assert client.post(ROUTE, headers={"Authorization": f"Bearer {denied_token}"}, json=body).status_code == 403
        foreign = client.post(ROUTE, headers=headers, json={**body, "deliveryId": "foreign", "processInstanceId": other})
        assert foreign.status_code == 404, foreign.text
        delivered = client.post(ROUTE, headers=headers, json=body)
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["processInstanceId"] == target
        assert delivered.json()["outcome"] == "delivered"
        assert client.post(ROUTE, headers=headers, json=body).json() == delivered.json()
        conflict = client.post(ROUTE, headers=headers, json={**body, "payload": {"changed": True}})
        assert conflict.status_code == 409, conflict.text
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, other_tenant)
        other_delivery = client.post(ROUTE, headers={"Authorization": f"Bearer {other_token}"}, json=body)
        assert other_delivery.status_code == 200, other_delivery.text
        assert other_delivery.json()["processInstanceId"] == other
    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, target).status == "complete"
        values = workflow._process_data(session, tenant_id=tenant, process_instance_id=target)
        assert values["order_status"] == "Paid"
        if correlated:
            assert values["paid_amount"] == 300
            assert session.get(ProcessInstanceModel, first).status == "waiting"
        assert session.get(ProcessInstanceModel, other) is None


def _start_receive_waits(tenant_id, sample, orders):
    from m8flow_core.models import ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.auth import encode_auth_token

    model = "payments/receive"
    with tenant_session(tenant_id) as session:
        admin = provision_member(session, tenant_id=tenant_id, role="tenant-admin")
        user_id = admin.id
        token = encode_auth_token(user=admin)
        save_model(session, tenant_id=tenant_id, user_id=user_id, path=model, fixture="",
                   xml=(FIXTURES / sample).read_text(encoding="utf-8"))

    instance_ids = []
    for order in orders:
        with tenant_session(tenant_id) as session:
            instance_id = workflow.start(session, tenant_id=tenant_id, user_id=user_id,
                                         process_model_identifier=model).id
        if order is not None:
            with tenant_session(tenant_id) as session:
                item = next(item for item in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
                            if item.process_instance_id == instance_id)
                workflow.claim(session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id)
                workflow.complete(session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id,
                                  task_payload={"order_id": order})
        with tenant_session(tenant_id) as session:
            assert session.get(ProcessInstanceModel, instance_id).status == "waiting"
        instance_ids.append(instance_id)
    return token, instance_ids


def test_mixed_receive_tasks_deliver_independently_over_http():
    from m8flow_core.models import MessageSubscriptionModel, ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant = new_tenant_id("mixed-receive")
    token, (first, target) = _start_receive_waits(tenant, "mixed-receive.bpmn", (501, 502))
    payment = {"messageName": "QA Payment received", "deliveryId": "payment-502",
               "payload": {"payment": {"orderId": 502, "amount": 300}}}
    verification = {"messageName": "QA Payment verified", "deliveryId": "verify-502",
                    "payload": {"verified": True}}

    def assert_waits(expected):
        with tenant_session(tenant) as session:
            subscriptions = session.scalars(select(MessageSubscriptionModel)).all()
            assert {(row.process_instance_id, row.message_name) for row in subscriptions} == expected
            assert len(subscriptions) == len(expected)

    assert_waits({(first, payment["messageName"]), (target, payment["messageName"])})
    headers = {"Authorization": f"Bearer {token}"}
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        early = client.post(ROUTE, headers=headers, json=verification)
        assert early.status_code == 404, early.text
        assert_waits({(first, payment["messageName"]), (target, payment["messageName"])})

        delivered = client.post(ROUTE, headers=headers, json=payment)
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["processInstanceId"] == target
        assert delivered.json()["outcome"] == "delivered"
        assert_waits({(first, payment["messageName"]), (target, verification["messageName"])})
        with tenant_session(tenant) as session:
            assert session.get(ProcessInstanceModel, target).status == "waiting"
            assert session.get(ProcessInstanceModel, first).status == "waiting"

        wrong_instance = client.post(ROUTE, headers=headers, json={**verification, "processInstanceId": first})
        assert wrong_instance.status_code == 409, wrong_instance.text
        assert wrong_instance.json()["error_code"] == "invalid_state"
        verified = client.post(ROUTE, headers=headers, json=verification)
        assert verified.status_code == 200, verified.text
        assert verified.json()["processInstanceId"] == target
        assert verified.json()["outcome"] == "delivered"
        assert_waits({(first, payment["messageName"])})

    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, target).status == "complete"
        assert session.get(ProcessInstanceModel, first).status == "waiting"
        values = workflow._process_data(session, tenant_id=tenant, process_instance_id=target)
        assert values["order_status"] == "Paid"
        assert values["paid_amount"] == 300
        assert values["verified"] is True


def test_receive_task_recovery_restores_missing_subscriptions_with_tenant_rls():
    from m8flow_core.models import MessageSubscriptionModel, ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant, other_tenant = new_tenant_id("recover-receive"), new_tenant_id("other-recover-receive")
    sample = "row47b-receive-task-simple.bpmn"
    token, (target,) = _start_receive_waits(tenant, sample, (None,))
    other_token, (other,) = _start_receive_waits(other_tenant, sample, (None,))
    body = {"messageName": "row47b Payment received", "deliveryId": "recovered-payment",
            "payload": {"payment": {"amount": 300}}}

    # Reproduce already-waiting snapshots whose subscription was never registered.
    guids = {}
    for tenant_id, instance_id in ((tenant, target), (other_tenant, other)):
        with tenant_session(tenant_id) as session:
            subscription = session.scalars(select(MessageSubscriptionModel)).one()
            assert subscription.process_instance_id == instance_id
            guids[tenant_id] = subscription.task_guid
            session.execute(delete(MessageSubscriptionModel).where(MessageSubscriptionModel.process_instance_id == instance_id))

    headers = {"Authorization": f"Bearer {token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        before = client.post(ROUTE, headers=headers, json=body)
        assert before.status_code == 404, before.text

        # The second run must leave exactly the same durable wait, including its task ID.
        for _ in range(2):
            with tenant_session(tenant) as session:
                workflow.recover_message_subscriptions(session, tenant_id=tenant)
                recovered = session.scalars(select(MessageSubscriptionModel)).one()
                assert (recovered.process_instance_id, recovered.task_guid, recovered.message_name) == (
                    target, guids[tenant], body["messageName"],
                )
                assert session.get(ProcessInstanceModel, target).status == "waiting"

        with tenant_session(other_tenant) as session:
            assert session.scalars(select(MessageSubscriptionModel)).all() == []
            assert session.get(ProcessInstanceModel, other).status == "waiting"
        foreign = client.post(ROUTE, headers=headers, json={**body, "processInstanceId": other})
        assert foreign.status_code == 404, foreign.text
        delivered = client.post(ROUTE, headers=headers, json=body)
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["processInstanceId"] == target
        assert delivered.json()["outcome"] == "delivered"

        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, other_tenant)
        untouched = client.post(ROUTE, headers=other_headers, json=body)
        assert untouched.status_code == 404, untouched.text
        with tenant_session(other_tenant) as session:
            workflow.recover_message_subscriptions(session, tenant_id=other_tenant)
            recovered = session.scalars(select(MessageSubscriptionModel)).one()
            assert (recovered.process_instance_id, recovered.task_guid) == (other, guids[other_tenant])
        other_delivery = client.post(ROUTE, headers=other_headers, json=body)
        assert other_delivery.status_code == 200, other_delivery.text
        assert other_delivery.json()["processInstanceId"] == other
        assert other_delivery.json()["outcome"] == "delivered"

    for tenant_id, instance_id in ((tenant, target), (other_tenant, other)):
        with tenant_session(tenant_id) as session:
            assert session.get(ProcessInstanceModel, instance_id).status == "complete"
            assert workflow._process_data(session, tenant_id=tenant_id, process_instance_id=instance_id)["order_status"] == "Paid"
            assert session.scalars(select(MessageSubscriptionModel)).all() == []
