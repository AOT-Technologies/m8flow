# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""An event-based gateway races an external message, sent over HTTP, against a timer."""

import pytest
from sqlalchemy import select

from .signal_gateway_support import make_timer_due
from .support import FIXTURES, new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")
MODEL = "events/message-gateway"
ROUTE = "/v1.0/m8flow/messages/correlate"


def _publish(tenant_id):
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.catalog import versioned

    source = (FIXTURES / "event_gateway" / "row63-event-gateway-message-timer.bpmn").read_bytes()
    with tenant_session(tenant_id) as session:
        admin = provision_member(session, tenant_id=tenant_id, role="tenant-admin")
        model = versioned.create(session, tenant_id, MODEL, name="Message gateway", files={"race.bpmn": source})
        versioned.publish(session, model, user_id=admin.id, username=admin.username)
        assert model.status == "published"
        return admin.id, encode_auth_token(user=admin)


def _place_order(tenant_id, user_id, order):
    """Start an instance and submit its order form, so it waits at the gateway."""
    from m8flow_core.models import ProcessInstanceModel

    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        instance_id = workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=MODEL
        ).id
    with tenant_session(tenant_id) as session:
        item = next(
            item
            for item in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
            if item.process_instance_id == instance_id
        )
        workflow.claim(session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id)
        workflow.complete(
            session, tenant_id=tenant_id, user_id=user_id, work_item_id=item.id, task_payload={"order_id": order}
        )
    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance_id).status == "waiting"
    return instance_id


def _state(tenant_id, instance_id):
    from m8flow_core.models import MessageSubscriptionModel, ProcessInstanceModel, SchedulerJobModel

    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        values = workflow._process_data(session, tenant_id=tenant_id, process_instance_id=instance_id)
        waits = [
            len(session.scalars(select(model).where(model.process_instance_id == instance_id)).all())
            for model in (MessageSubscriptionModel, SchedulerJobModel)
        ]
        return session.get(ProcessInstanceModel, instance_id).status, values.get("outcome"), values.get("payment"), waits


@pytest.mark.parametrize("winner", ["message", "timer"])
def test_first_event_selects_the_branch(winner):
    from m8flow_backend import scheduler
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant, other_tenant = new_tenant_id("message-gateway"), new_tenant_id("other-message-gateway")
    user_id, token = _publish(tenant)
    raced = _place_order(tenant, user_id, 202)
    other_order = _place_order(tenant, user_id, 201)
    other_user_id, _ = _publish(other_tenant)
    foreign = _place_order(other_tenant, other_user_id, 202)
    untouched = ("waiting", None, None, [1, 1])
    assert _state(tenant, raced) == untouched

    body = {"messageName": "row63 Payment received", "deliveryId": "payment-202", "payload": {"orderId": 202}}
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)

        def send(**changes):
            return client.post(ROUTE, headers={"Authorization": f"Bearer {token}"}, json={**body, **changes})

        if winner == "message":
            delivered = send()
            assert delivered.status_code == 200, delivered.text
            assert delivered.json()["processInstanceId"] == raced
            assert delivered.json()["outcome"] == "delivered"
            assert send().json() == delivered.json()
            expected = ("complete", "paid", {"orderId": 202}, [0, 0])
        else:
            make_timer_due(tenant, raced)
            assert scheduler.poll_due_jobs() == 1
            expected = ("complete", "timed out", None, [0, 0])
        assert _state(tenant, raced) == expected

        late = send(deliveryId="late")
        assert late.status_code == 404, late.text
    assert scheduler.poll_due_jobs() == 0
    assert _state(tenant, raced) == expected
    assert _state(tenant, other_order) == untouched
    assert _state(other_tenant, foreign) == untouched
