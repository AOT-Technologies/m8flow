# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Conditional start events over HTTP against the real Postgres runtime role."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from .support import new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

MODEL = "inventory/reorder"
FACTS = "/v1.0/m8flow/process-models/inventory:reorder/facts"
BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
 xmlns:m8flow="https://m8flow.io/schema/bpmn/1.0"
 id="Definitions_reorder" targetNamespace="https://example.test/reorder">
  <bpmn:process id="Process_reorder" isExecutable="true">
    <bpmn:startEvent id="StartEvent_low">
      <bpmn:extensionElements><m8flow:conditionalStart key="sku" /></bpmn:extensionElements>
      <bpmn:conditionalEventDefinition>
        <bpmn:condition xsi:type="bpmn:tFormalExpression">stock_level &lt; 50</bpmn:condition>
      </bpmn:conditionalEventDefinition>
    </bpmn:startEvent>
    <bpmn:sequenceFlow id="Flow_start" sourceRef="StartEvent_low" targetRef="Task_reorder" />
    <bpmn:userTask id="Task_reorder" />
    <bpmn:sequenceFlow id="Flow_done" sourceRef="Task_reorder" targetRef="EndEvent_done" />
    <bpmn:endEvent id="EndEvent_done" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_pushed_facts_start_one_instance_per_true_edge_within_the_tenant():
    from m8flow_core.models import ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant = new_tenant_id("conditional")
    other = new_tenant_id("conditional-other")
    tokens = {}
    with tenant_session(tenant) as session:
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        save_model(session, tenant_id=tenant, user_id=admin.id, path=MODEL, fixture="", xml=BPMN)
        for role in ("editor", "submitter", "viewer"):
            tokens[role] = encode_auth_token(user=provision_member(session, tenant_id=tenant, role=role))
    with tenant_session(other) as session:
        other_admin = provision_member(session, tenant_id=other, role="tenant-admin")
        other_token = encode_auth_token(user=other_admin)

    def bearer(role):
        return {"Authorization": f"Bearer {tokens[role]}"}

    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        # A manual start is refused: it supplies no variables that meet the condition.
        manual = client.post("/v1.0/m8flow/process-models/inventory:reorder/start", headers=bearer("editor"))
        assert manual.status_code == 422, manual.text

        assert client.post(FACTS, headers=bearer("viewer"), json={"facts": {"stock_level": 10}, "key": "A1"}).status_code == 403
        missing_key = client.post(FACTS, headers=bearer("editor"), json={"facts": {"stock_level": 10}})
        assert missing_key.status_code == 400, missing_key.text

        written = client.post(
            FACTS, headers=bearer("submitter"),
            json={"facts": {"stock_level": 10}, "key": "A1", "deliveryId": "erp-1"},
        )
        assert written.status_code == 200, written.text
        assert [start["action"] for start in written.json()["starts"]] == ["queued"]
        again = client.post(FACTS, headers=bearer("submitter"), json={"facts": {"stock_level": 5}, "key": "A1"})
        assert [start["action"] for start in again.json()["starts"]] == ["none"]

        facts = client.get(FACTS, headers=bearer("viewer"))
        assert facts.status_code == 200, facts.text
        assert [(row["key"], row["name"], row["value"]) for row in facts.json()] == [("A1", "stock_level", 5)]
        log = client.get(f"{FACTS}/log", headers=bearer("viewer")).json()
        assert [row["deliveryId"] for row in log] == [None, "erp-1"]

        assert client.put(
            "/v1.0/m8flow/process-models/inventory:reorder/fact-sources/stock_level", headers=bearer("submitter"),
            json={"connector": "erp/Stock", "valuePath": "qty", "intervalSeconds": 300},
        ).status_code == 403
        source = client.put(
            "/v1.0/m8flow/process-models/inventory:reorder/fact-sources/stock_level", headers=bearer("editor"),
            json={"connector": "erp/Stock", "valuePath": "qty", "intervalSeconds": 300, "enabled": False},
        )
        assert source.status_code == 200, source.text
        assert client.delete(
            "/v1.0/m8flow/process-models/inventory:reorder/fact-sources/stock_level", headers=bearer("editor"),
        ).status_code == 200

        # The other tenant cannot see or feed this tenant's model.
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, other)
        other_headers = {"Authorization": f"Bearer {other_token}"}
        assert client.get(FACTS, headers=other_headers).status_code == 404
        assert client.post(FACTS, headers=other_headers, json={"facts": {"stock_level": 1}, "key": "A1"}).status_code == 404

    with tenant_session(tenant) as session:
        workflow.run_due(session, now=datetime.now(timezone.utc) + timedelta(seconds=5), tenant_id=tenant)
        session.commit()
    with tenant_session(tenant) as session:
        instances = session.query(ProcessInstanceModel).filter_by(m8f_tenant_id=tenant).all()
        assert [(row.process_model_identifier, row.status) for row in instances] == [(MODEL, "user_input_required")]

    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        [start] = client.get(
            "/v1.0/m8flow/process-models/inventory:reorder/conditional-starts", headers=bearer("viewer"),
        ).json()
        assert start["startEventId"] == "StartEvent_low"
        assert [(row["key"], row["lastResult"]) for row in start["keys"]] == [("A1", True)]
        assert start["keys"][0]["lastProcessInstanceId"] == instances[0].id
