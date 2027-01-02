# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Publishing and deleting shared DMN files under row-level security."""

from __future__ import annotations

import threading

import pytest

from m8flow_backend import workflow
from m8flow_backend.catalog import decisions, dmn_library, versioned
from m8flow_backend.errors import ApiError

from .support import new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

DMN = (
    '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="d" name="n" namespace="x">'
    '<decision id="discount" name="Discount"><decisionTable id="t"><input id="i"><inputExpression id="e" '
    'typeRef="integer"><text>1</text></inputExpression></input><output id="o" name="discount" typeRef="string"/>'
    '<rule id="r"><inputEntry id="ie"><text>1</text></inputEntry><outputEntry id="oe"><text>"v1"</text></outputEntry>'
    "</rule></decisionTable></decision></definitions>"
)
BPMN = (
    '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:s="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="x"><process id="p" isExecutable="true">'
    '<startEvent id="start"/><businessRuleTask id="rule"><extensionElements><s:calledDecisionId>'
    "library:discounts:discount@latest</s:calledDecisionId></extensionElements></businessRuleTask>"
    '<endEvent id="end"/><sequenceFlow id="f1" sourceRef="start" targetRef="rule"/>'
    '<sequenceFlow id="f2" sourceRef="rule" targetRef="end"/></process></definitions>'
)


def test_a_delete_waits_for_a_publish_that_starts_using_the_dmn(host_db):
    decisions.install_resolver_at_boot()
    tenant_id = new_tenant_id("dmn-library")
    with tenant_session(tenant_id) as session:
        user_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        entry = dmn_library.create(
            session, tenant_id, "discounts", display_name="Discounts", description="", dmn_xml=DMN,
        )
        dmn_library.publish(session, entry, username="editor")

    outcome: list[str] = []

    def delete() -> None:
        try:
            with tenant_session(tenant_id) as other:
                dmn_library.delete(other, dmn_library.for_write(other, tenant_id, "discounts", expected=None))
            outcome.append("deleted")
        except ApiError as exc:
            outcome.append(exc.error_code)

    with tenant_session(tenant_id) as session:
        model = versioned.create(session, tenant_id, "m/uses", name="Uses", files={"main.bpmn": BPMN.encode()})
        versioned.publish(session, model, user_id=user_id, username="editor")
        thread = threading.Thread(target=delete)
        thread.start()
        thread.join(1)
        assert thread.is_alive()  # waits for this transaction
    thread.join(20)
    assert outcome == ["dmn_in_use"]

    decisions.clear_cache()
    with tenant_session(tenant_id) as session:
        instance = workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier="m/uses")
        assert instance.status == "complete"
        assert '"discount": "v1"' in instance.workflow_state_json
