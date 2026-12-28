# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Timer Start publishing and scheduled invocation of external called processes."""

import pytest
from sqlalchemy import select

from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.scheduler_job import SchedulerJobModel

from m8flow_backend.catalog import versioned, versions
from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases
from m8flow_backend.scheduler import poll_due_jobs

from .support import new_tenant_id, provision_member, tenant_session


pytestmark = pytest.mark.usefixtures("host_db")

PARENT = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:timer-call">
  <process id="timer_parent" isExecutable="true">
    <startEvent id="start">
      <timerEventDefinition><timeDate>'2000-01-01T00:00:00+00:00'</timeDate></timerEventDefinition>
    </startEvent>
    <callActivity id="call" calledElement="timer_child"/>
    <callActivity id="call_second" calledElement="timer_second_child"/>
    <scriptTask id="check" scriptFormat="python"><script>assert child_called and second_child_called</script></scriptTask>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="call"/>
    <sequenceFlow id="f2" sourceRef="call" targetRef="call_second"/>
    <sequenceFlow id="f3" sourceRef="call_second" targetRef="check"/>
    <sequenceFlow id="f4" sourceRef="check" targetRef="end"/>
  </process>
</definitions>
"""

CHILD = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:timer-call">
  <process id="timer_child" isExecutable="true">
    <startEvent id="start"/>
    <scriptTask id="work" scriptFormat="python"><script>child_called = True</script></scriptTask>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="work"/>
    <sequenceFlow id="f2" sourceRef="work" targetRef="end"/>
  </process>
</definitions>
"""

def _publish(session, tenant_id, user, model_id, xml):
    model = versioned.create(
        session, tenant_id, model_id, name=model_id, primary="model.bpmn",
        files={"model.bpmn": xml.encode()},
    )
    versioned.publish(session, model, user_id=user.id, username=user.username)
    assert model.status == "published"
    return versions.release(session, model, model.latest_version)


def test_timer_start_call_activity_publish_and_fire(host_db):
    tenant_id = new_tenant_id("timer-call")
    other_tenant = new_tenant_id("timer-call-other")
    model_id = "timers/parent"
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        child = _publish(session, tenant_id, user, "timers/child", CHILD)
        second = _publish(
            session, tenant_id, user, "timers/second-child",
            CHILD.replace("timer_child", "timer_second_child").replace("child_called", "second_child_called"),
        )
        parent = _publish(session, tenant_id, user, model_id, PARENT)
        definition = session.scalar(select(BpmnProcessDefinitionModel).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.process_xml_digest == versions.definition_digest(parent, "model.bpmn"),
        ))
        assert definition is not None
        jobs = session.scalars(select(SchedulerJobModel).where(
            SchedulerJobModel.m8f_tenant_id == tenant_id,
            SchedulerJobModel.bpmn_process_definition_id == definition.id,
        )).all()
        assert len(jobs) == 1 and jobs[0].job_type == "timer_start"
        assert session.scalars(select(ProcessInstanceModel)).all() == []
        expected_releases = {
            "timer_child": {
                "model_id": "timers/child",
                "reference": versions.definition_reference(child),
                "file_name": "model.bpmn",
            },
            "timer_second_child": {
                "model_id": "timers/second-child",
                "reference": versions.definition_reference(second),
                "file_name": "model.bpmn",
            },
        }

    with tenant_session(other_tenant) as session:
        user = provision_member(session, tenant_id=other_tenant, role="editor")
        _publish(
            session, other_tenant, user, "timers/child",
            CHILD.replace("child_called = True", "raise ValueError('wrong tenant')"),
        )

    # One poll schedules the occurrence, and a subsequent poll executes it.
    assert poll_due_jobs() >= 1
    assert poll_due_jobs() >= 1
    poll_due_jobs()
    with tenant_session(tenant_id) as session:
        instances = session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier == model_id,
        )).all()
        assert len(instances) == 1 and instances[0].status == "complete"
        snapshot = session.get(ProcessInstanceCalledReleases, (tenant_id, instances[0].id))
        assert snapshot is not None and snapshot.releases == expected_releases
        assert session.scalars(select(SchedulerJobModel)).all() == []

    with tenant_session(other_tenant) as session:
        assert session.scalars(select(ProcessInstanceModel)).all() == []
