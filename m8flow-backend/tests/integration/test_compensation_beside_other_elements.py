# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Compensation in a model that also has call activities, loops, errors and event subprocesses."""

import pytest
from m8flow_core import api
from sqlalchemy import select

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.work_item import WorkItemModel

from m8flow_backend import workflow
from m8flow_backend.catalog import versioned
from m8flow_backend.errors import ApiError

from .support import new_tenant_id, provision_member, tenant_session


pytestmark = pytest.mark.usefixtures("host_db")

PARENT = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:compensation-beside">
  <error id="refused" errorCode="REFUSED"/>
  <signal id="notice" name="Compensation beside notice"/>
  <process id="beside_parent" isExecutable="true">
    <startEvent id="start"/>
    <subProcess id="submit" name="Submit request">
      <startEvent id="submit_start"/>
      <scriptTask id="pay" name="Take payment"><script>paid = True</script></scriptTask>
      <boundaryEvent id="undo" name="Undo payment" attachedToRef="pay" cancelActivity="false"><compensateEventDefinition/></boundaryEvent>
      <association id="to_refund" sourceRef="undo" targetRef="refund"/>
      <scriptTask id="refund" isForCompensation="true"><script>refunded = True</script></scriptTask>
      <endEvent id="submit_end"/>
      <sequenceFlow id="s1" sourceRef="submit_start" targetRef="pay"/>
      <sequenceFlow id="s2" sourceRef="pay" targetRef="submit_end"/>
    </subProcess>
    <subProcess id="review" name="Review request">
      <startEvent id="review_start"/>
      <callActivity id="close" name="Close request" calledElement="beside_child"/>
      <scriptTask id="repeat"><multiInstanceLoopCharacteristics><loopCardinality>2</loopCardinality></multiInstanceLoopCharacteristics><script>checked = True</script></scriptTask>
      <scriptTask id="refuse"><script>raise BpmnError("REFUSED")</script></scriptTask>
      <endEvent id="review_end"/>
      <sequenceFlow id="r1" sourceRef="review_start" targetRef="close"/>
      <sequenceFlow id="r2" sourceRef="close" targetRef="repeat"/>
      <sequenceFlow id="r3" sourceRef="repeat" targetRef="refuse"/>
      <sequenceFlow id="r4" sourceRef="refuse" targetRef="review_end"/>
    </subProcess>
    <boundaryEvent id="review_refused" attachedToRef="review"><errorEventDefinition errorRef="refused"/></boundaryEvent>
    <intermediateThrowEvent id="undo_all"><compensateEventDefinition/></intermediateThrowEvent>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="submit"/>
    <sequenceFlow id="f2" sourceRef="submit" targetRef="review"/>
    <sequenceFlow id="f3" sourceRef="review" targetRef="end"/>
    <sequenceFlow id="f4" sourceRef="review_refused" targetRef="undo_all"/>
    <sequenceFlow id="f5" sourceRef="undo_all" targetRef="end"/>
    <subProcess id="on_notice" triggeredByEvent="true">
      <startEvent id="notice_start" isInterrupting="false"><signalEventDefinition signalRef="notice"/></startEvent>
      <endEvent id="notice_end"/>
      <sequenceFlow id="n1" sourceRef="notice_start" targetRef="notice_end"/>
    </subProcess>
  </process>
</definitions>
"""

# The task id is also the id of the compensated task in the parent.
CHILD = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:compensation-beside">
  <process id="beside_child" isExecutable="true">
    <startEvent id="start"/>
    <userTask id="pay" name="Confirm closing"/>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="pay"/>
    <sequenceFlow id="f2" sourceRef="pay" targetRef="end"/>
  </process>
</definitions>
"""


def _create(session, tenant_id, model_id, xml):
    return versioned.create(
        session, tenant_id, model_id, name=model_id, primary="model.bpmn",
        files={"model.bpmn": xml.encode()},
    )


def test_model_saves_publishes_runs_and_undoes_only_the_compensated_task():
    tenant_id = new_tenant_id("compensation-beside")
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        for model_id, xml in (("beside/child", CHILD), ("beside/parent", PARENT)):
            model = _create(session, tenant_id, model_id, xml)
            versioned.publish(session, model, user_id=user.id, username=user.username)
            assert model.status == "published"
        instance_id = workflow.start(
            session, tenant_id=tenant_id, user_id=user.id, process_model_identifier="beside/parent"
        ).id
        user_id = user.id

    with tenant_session(tenant_id) as session:
        item = session.scalars(select(WorkItemModel).where(WorkItemModel.process_instance_id == instance_id)).one()
        ids = {"tenant_id": tenant_id, "work_item_id": item.id, "user_id": user_id}
        workflow.claim(session, **ids)
        workflow.complete(session, **ids, task_payload={})

    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance_id).status == "complete"
        journal = api.execute_query(session, api.GetProcessInstanceCompensationsQuery(tenant_id, instance_id))
        assert [(row.activity_id, row.status) for row in journal if row.handler_id] == [("pay", "completed")]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            '<association id="to_refund" sourceRef="undo" targetRef="refund"/>',
            "",
            "Compensation boundary 'Undo payment' on 'Take payment' has no handler",
        ),
        (
            '<intermediateThrowEvent id="undo_all"><compensateEventDefinition/></intermediateThrowEvent>',
            '<callActivity id="bill" name="Send bill" calledElement="beside_child"/>'
            '<intermediateThrowEvent id="undo_all"><compensateEventDefinition activityRef="bill"/></intermediateThrowEvent>',
            "Call activity 'Send bill' can't be compensated yet",
        ),
    ],
    ids=["boundary-without-handler", "compensated-call-activity"],
)
def test_save_names_what_compensation_cannot_handle(old, new, message):
    assert old in PARENT
    tenant_id = new_tenant_id("compensation-refused")
    with tenant_session(tenant_id) as session:
        with pytest.raises(ApiError) as error:
            _create(session, tenant_id, "beside/refused", PARENT.replace(old, new))
    assert (error.value.status_code, error.value.error_code, error.value.message) == (400, "unsupported_bpmn", message)
