# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal Start publishing and upgrade with external called processes."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.signals import SignalDeliveryModel, SignalSubscriptionModel

from m8flow_backend import workflow
from m8flow_backend.catalog import versioned, versions
from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases
from m8flow_backend.scheduler import poll_signal_deliveries_task

from .support import new_tenant_id, provision_member, tenant_session


pytestmark = pytest.mark.usefixtures("host_db")

PARENT = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signal-call">
  <signal id="notice" name="Call child"/>
  <process id="signal_parent" isExecutable="true">
    <startEvent id="start"><signalEventDefinition signalRef="notice"/></startEvent>
    <callActivity id="call" calledElement="signal_child"/>
    <callActivity id="call_second" calledElement="signal_second_child"/>
    <scriptTask id="check" scriptFormat="python"><script>assert child_called and second_child_called</script></scriptTask>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="call"/>
    <sequenceFlow id="f2" sourceRef="call" targetRef="call_second"/>
    <sequenceFlow id="f3" sourceRef="check" targetRef="end"/>
    <sequenceFlow id="f4" sourceRef="call_second" targetRef="check"/>
  </process>
</definitions>
"""

CHILD = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signal-call">
  <process id="signal_child" isExecutable="true">
    <startEvent id="start"/>
    <scriptTask id="work" scriptFormat="python"><script>child_called = True</script></scriptTask>
    <endEvent id="end"/>
    <sequenceFlow id="f1" sourceRef="start" targetRef="work"/>
    <sequenceFlow id="f2" sourceRef="work" targetRef="end"/>
  </process>
</definitions>
"""

SENDER = """\
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signal-call">
  <signal id="notice" name="Call child"/>
  <process id="signal_sender" isExecutable="true">
    <startEvent id="start"/>
    <endEvent id="end"><signalEventDefinition signalRef="notice"/></endEvent>
    <sequenceFlow id="f1" sourceRef="start" targetRef="end"/>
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


def test_signal_call_activity_publish_and_existing_release_upgrade(host_db, monkeypatch):
    tenant_id = new_tenant_id("signal-call")
    other_tenant = new_tenant_id("signal-call-other")
    fresh_model = "signals/fresh"
    legacy_model = "signals/legacy"
    sender_model = "signals/sender"
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        user_id = user.id
        # Signal metadata can be imported before an external child is deployed.
        _publish(session, tenant_id, user, fresh_model, PARENT)
        _publish(session, tenant_id, user, "signals/child", CHILD)
        _publish(
            session, tenant_id, user, "signals/second-child",
            CHILD.replace("signal_child", "signal_second_child").replace("child_called", "second_child_called"),
        )
        _publish(session, tenant_id, user, sender_model, SENDER)
        # Simulate a published catalog release that predates Signal Start
        # deployment. The backfill must import it, not merely reconcile IDs.
        legacy = versions.initialize(
            session, tenant_id, legacy_model,
            versions.snapshot({"model.bpmn": PARENT.replace("signal_parent", "legacy_parent").encode()},
                              primary="model.bpmn"),
            status="published", display_name=legacy_model,
        )
        release = versions.release(session, legacy, legacy.latest_version)
        assert session.scalar(select(BpmnProcessDefinitionModel.id).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant_id,
            BpmnProcessDefinitionModel.process_xml_digest == versions.definition_digest(release, "model.bpmn"),
        )) is None
        assert session.scalars(select(SignalSubscriptionModel.process_model_identifier).where(
            SignalSubscriptionModel.m8f_tenant_id == tenant_id, SignalSubscriptionModel.kind == "start",
        )).all() == [fresh_model]

    with tenant_session(other_tenant) as session:
        user = provision_member(session, tenant_id=other_tenant, role="editor")
        _publish(
            session, other_tenant, user, "signals/child",
            CHILD.replace("child_called = True", "raise ValueError('wrong tenant')"),
        )

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    with monkeypatch.context() as mp:
        mp.setenv("M8FLOW_BACKEND_DATABASE_URI", host_db.admin_uri)
        command.downgrade(cfg, "core_signal_start_progress")
        command.upgrade(cfg, "head")

    with tenant_session(tenant_id) as session:
        subscriptions = session.scalars(select(SignalSubscriptionModel).where(
            SignalSubscriptionModel.m8f_tenant_id == tenant_id, SignalSubscriptionModel.kind == "start",
        )).all()
        assert {row.process_model_identifier for row in subscriptions} == {fresh_model, legacy_model}
        assert len(subscriptions) == 2
        assert all(row.active for row in subscriptions)
        model = versions.state(session, tenant_id, legacy_model)
        assert model.status == "published" and not model.deleted
        workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=sender_model)

    assert poll_signal_deliveries_task.apply().get() >= 2
    assert poll_signal_deliveries_task.apply().get() == 0
    with tenant_session(tenant_id) as session:
        instances = session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant_id,
            ProcessInstanceModel.process_model_identifier.in_([fresh_model, legacy_model]),
        )).all()
        assert {row.process_model_identifier for row in instances} == {fresh_model, legacy_model}
        assert len(instances) == 2 and all(row.status == "complete" for row in instances)
        child = versions.state(session, tenant_id, "signals/child")
        child_release = versions.release(session, child, child.latest_version)
        second_child = versions.state(session, tenant_id, "signals/second-child")
        second_child_release = versions.release(session, second_child, second_child.latest_version)
        for instance in instances:
            assert session.get(ProcessInstanceCalledReleases, (tenant_id, instance.id)).releases == {
                "signal_child": {
                    "model_id": "signals/child",
                    "reference": versions.definition_reference(child_release),
                    "file_name": "model.bpmn",
                },
                "signal_second_child": {
                    "model_id": "signals/second-child",
                    "reference": versions.definition_reference(second_child_release),
                    "file_name": "model.bpmn",
                },
            }
        deliveries = session.scalars(select(SignalDeliveryModel).where(
            SignalDeliveryModel.m8f_tenant_id == tenant_id,
        )).all()
        assert len(deliveries) == 2 and all(row.status == "delivered" for row in deliveries)
    with tenant_session(other_tenant) as session:
        assert session.scalars(select(ProcessInstanceModel)).all() == []
