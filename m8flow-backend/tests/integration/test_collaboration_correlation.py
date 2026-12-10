# SPDX-License-Identifier: Apache-2.0
"""Correlated collaboration save, publication and delivery under PostgreSQL RLS."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest
from m8flow_core import api
from m8flow_core.models import ProcessInstanceModel
from sqlalchemy import select

from .support import new_tenant_id, provision_member, tenant_session

pytestmark = [
    pytest.mark.usefixtures("host_db"),
    pytest.mark.skipif(
        not hasattr(api.CorrelateMessageCommand, "collaboration_correlation_key"),
        reason="requires the collaboration-correlation core wheel",
    ),
]
SOURCE = (Path(__file__).resolve().parents[1] / "fixtures/correlated-collaboration.bpmn").read_bytes()
MODEL = "orders/correlated"
ROUTE = "/v1.0/m8flow/messages/correlate"


def provision(tenant):
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.catalog import versioned

    with tenant_session(tenant) as session:
        editor = provision_member(session, tenant_id=tenant, role="editor")
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        model = versioned.create(session, tenant, MODEL, name="Correlated orders", files={"orders.bpmn": SOURCE})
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


@pytest.mark.parametrize("delivery", ["internal", "external"])
def test_save_publish_and_route_to_correct_instance_under_rls(delivery):
    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant, other = new_tenant_id("correlation"), new_tenant_id("correlation-other")
    editor, _, editor_token, admin_token = provision(tenant)
    other_editor, _, _, _ = provision(other)
    target = start(tenant, editor)
    different_property = start(tenant, editor, order=18)
    different_group = start(tenant, editor, group="other")
    foreign = start(other, other_editor)
    if delivery == "internal":
        start(tenant, editor, process="Sender")
        with tenant_session(tenant) as session:
            assert workflow.run_due(session, tenant_id=tenant, now=datetime.now(UTC)) == 1
    else:
        body = {
            "messageName": "Order received", "deliveryId": "order-17", "collaborationCorrelationKey": "group",
            "payload": {"order": {"id": 17, "region": "west"}},
        }
        with create_app().test_client() as client:
            client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
            assert client.post(ROUTE, headers={"Authorization": f"Bearer {editor_token}"}, json=body).status_code == 403
            headers = {"Authorization": f"Bearer {admin_token}"}
            response = client.post(ROUTE, headers=headers, json=body)
            assert response.status_code == 200, response.text
            assert response.json()["processInstanceId"] == target
            assert client.post(ROUTE, headers=headers, json=body).json() == response.json()
            assert client.post(ROUTE, headers=headers, json={**body, "collaborationCorrelationKey": "other"}).status_code == 409
            assert client.post(ROUTE, headers=headers, json={**body, "deliveryId": "mismatch", "processInstanceId": different_group}).status_code == 404
    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, target).status == "complete"
        assert session.get(ProcessInstanceModel, different_property).status == "waiting"
        assert session.get(ProcessInstanceModel, different_group).status == "waiting"
        assert foreign not in session.scalars(select(ProcessInstanceModel.id)).all()
    with tenant_session(other) as session:
        assert session.get(ProcessInstanceModel, foreign).status == "waiting"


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
