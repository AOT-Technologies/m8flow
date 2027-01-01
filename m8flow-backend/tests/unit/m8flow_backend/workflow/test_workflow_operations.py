# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from m8flow_backend import catalog, identity, workflow
from m8flow_backend.errors import ApiError

BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "invoice_approval_poc.bpmn"


def test_complete_maps_core_errors_before_inspecting_task_wrapper(db_session, monkeypatch):
    from m8flow_core.errors import InvalidStateError

    core_error = InvalidStateError("task is already complete")
    core_error.task = SimpleNamespace(id="automatic-task")
    work_item = SimpleNamespace(
        process_instance_id=42,
        m8f_tenant_id="tenant-a",
        task_guid="user-task",
    )
    monkeypatch.setattr(db_session, "get", lambda *_args, **_kwargs: work_item)
    monkeypatch.setattr(workflow, "_reject_task_write_if_instance_suspended", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(workflow, "_reject_in_app_completion_of_external_form_task", lambda *_args, **_kwargs: None)

    def _raise_core_error(*_args, **_kwargs):
        raise core_error

    monkeypatch.setattr(workflow.api, "execute_command", _raise_core_error)

    with pytest.raises(ApiError) as raised:
        workflow.complete(
            db_session,
            tenant_id="tenant-a",
            work_item_id=1,
            user_id=2,
        )

    assert raised.value.error_code == "invalid_state"
    assert raised.value.status_code == 409
    assert raised.value.message == "task is already complete"


def test_complete_commits_flushed_compensation_checkpoint(db_session, monkeypatch):
    from m8flow_backend.errors import ApiError
    from m8flow_core.errors import BpmnCoreError

    core_error = BpmnCoreError("compensation handler failed")
    core_error.compensation_recovery_flushed = True
    execute = Mock(side_effect=core_error)
    commit = Mock(wraps=db_session.commit)
    monkeypatch.setattr(workflow.api, "execute_command", execute)
    monkeypatch.setattr(db_session, "commit", commit)

    with pytest.raises(ApiError) as raised:
        workflow.complete(db_session, tenant_id="tenant-a", work_item_id=1, user_id=2)

    assert raised.value.error_code == "compensation_failed"
    assert raised.value.status_code == 500
    assert raised.value.__cause__ is core_error
    execute.assert_called_once()
    commit.assert_called_once_with()


def test_complete_propagates_same_named_exception_from_unrelated_module(db_session, monkeypatch, caplog):
    exception_type = type("WorkflowTaskException", (RuntimeError,), {})
    ordinary_error = exception_type("ordinary completion failure")
    ordinary_error.task = SimpleNamespace(id="not-a-core-wrapper")
    ordinary_error.task.task_spec = SimpleNamespace(bpmn_name="Unrelated task")
    work_item = SimpleNamespace(
        process_instance_id=42,
        m8f_tenant_id="tenant-a",
        task_guid="user-task",
    )
    monkeypatch.setattr(db_session, "get", lambda *_args, **_kwargs: work_item)
    monkeypatch.setattr(workflow, "_reject_task_write_if_instance_suspended", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(workflow, "_reject_in_app_completion_of_external_form_task", lambda *_args, **_kwargs: None)

    def _raise_ordinary_error(*_args, **_kwargs):
        raise ordinary_error

    monkeypatch.setattr(workflow.api, "execute_command", _raise_ordinary_error)

    with pytest.raises(RuntimeError, match="ordinary completion failure") as raised:
        workflow.complete(
            db_session,
            tenant_id="tenant-a",
            work_item_id=1,
            user_id=2,
        )

    assert raised.value is ordinary_error
    assert "Propagating unrecognized task-context exception" in caplog.text


def test_workflow_task_exception_context_requires_spiff_module_and_task_spec():
    task = SimpleNamespace(
        id="script-task",
        task_spec=SimpleNamespace(bpmn_name="Failing script"),
    )
    exception_type = type(
        "WorkflowTaskException",
        (RuntimeError,),
        {"__module__": "SpiffWorkflow.bpmn.exceptions"},
    )
    wrapped_error = exception_type("script step failed")
    wrapped_error.task = task

    assert workflow._workflow_task_exception_context(wrapped_error) == (task, task.task_spec)

    wrapped_error.task = SimpleNamespace(id="script-task")
    assert workflow._workflow_task_exception_context(wrapped_error) is None


@pytest.mark.parametrize("failure_kind", ["service", "script"])
@pytest.mark.parametrize("completion_context", ["missing", "incomplete", "tenant_mismatch"])
def test_complete_does_not_commit_automatic_failure_without_verified_submission(
    db_session, monkeypatch, caplog, failure_kind, completion_context
):
    from m8flow_core.errors import ServiceTaskExecutionError

    tenant_id = "tenant-a\r\nforged"
    process_instance_id = "42\r\nforged"

    if failure_kind == "service":
        failure = ServiceTaskExecutionError("connector failed")
    else:
        exception_type = type(
            "WorkflowTaskException",
            (RuntimeError,),
            {"__module__": "SpiffWorkflow.bpmn.exceptions"},
        )
        failure = exception_type("script failed")
        failure.task = SimpleNamespace(
            id="script-task",
            task_spec=SimpleNamespace(bpmn_name="Failing script"),
        )

    if completion_context == "missing":
        work_item = None
    else:
        work_item = SimpleNamespace(
            id=1,
            process_instance_id=process_instance_id,
            m8f_tenant_id="tenant-b" if completion_context == "tenant_mismatch" else tenant_id,
            task_guid="user-task",
        )

    monkeypatch.setattr(db_session, "get", lambda *_args, **_kwargs: work_item)
    monkeypatch.setattr(db_session, "scalar", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(workflow, "_reject_task_write_if_instance_suspended", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(workflow, "_reject_in_app_completion_of_external_form_task", lambda *_args, **_kwargs: None)
    commit_calls: list[bool] = []
    command_calls: list[object] = []
    monkeypatch.setattr(db_session, "commit", lambda: commit_calls.append(True))

    def _raise_failure(_session, command):
        command_calls.append(command)
        raise failure

    monkeypatch.setattr(workflow.api, "execute_command", _raise_failure)

    with pytest.raises(type(failure)) as raised:
        workflow.complete(db_session, tenant_id=tenant_id, work_item_id=1, user_id=2)

    assert raised.value is failure
    assert commit_calls == []
    # The failed wrapper is the only command attempted. In particular, the
    # recovery path must not try to error a process instance when the work item
    # is absent or belongs to a different tenant.
    assert len(command_calls) == 1
    assert type(command_calls[0]).__name__ == "CompleteTaskCommand"
    warning = next(record for record in caplog.records if record.getMessage().startswith("Not committing"))
    assert warning.tenant_id == "tenant-aforged"
    if completion_context in {"missing", "tenant_mismatch"}:
        assert warning.process_instance_id == "None"
    else:
        assert warning.process_instance_id == "42forged"
    assert "\r" not in warning.tenant_id and "\n" not in warning.tenant_id
    assert "\r" not in warning.process_instance_id and "\n" not in warning.process_instance_id


def test_script_automatic_step_error_masks_token_in_response_and_record(db_session, monkeypatch):
    from m8flow_backend.errors import ApiError

    exception_type = type(
        "WorkflowTaskException",
        (RuntimeError,),
        {"__module__": "SpiffWorkflow.bpmn.exceptions"},
    )
    failure = exception_type("script failed with token=script-secret-123")
    failure.task = SimpleNamespace(
        id="failed-script-task",
        task_spec=SimpleNamespace(bpmn_name="Failing script"),
    )
    work_item = SimpleNamespace(
        id=1,
        process_instance_id=42,
        m8f_tenant_id="tenant-a",
        task_guid="submitted-user-task",
    )
    monkeypatch.setattr(db_session, "get", lambda *_args, **_kwargs: work_item)
    monkeypatch.setattr(db_session, "scalar", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(workflow, "_reject_task_write_if_instance_suspended", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(workflow, "_reject_in_app_completion_of_external_form_task", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(workflow, "_record_task_completed_event_if_missing", lambda *_args, **_kwargs: False)
    recorded_errors: list[dict[str, object]] = []
    monkeypatch.setattr(
        workflow,
        "_record_process_instance_error",
        lambda _session, **kwargs: recorded_errors.append(kwargs),
    )
    monkeypatch.setattr(workflow, "record_task_completed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(db_session, "commit", lambda: None)
    command_calls = 0

    def _execute_command(_session, _command):
        nonlocal command_calls
        command_calls += 1
        if command_calls == 1:
            raise failure
        return None

    monkeypatch.setattr(workflow.api, "execute_command", _execute_command)

    with pytest.raises(ApiError) as raised:
        workflow.complete(db_session, tenant_id="tenant-a", work_item_id=1, user_id=2)

    body = raised.value.to_dict()
    assert "script-secret-123" not in body["message"]
    assert "script-secret-123" not in body["automatic_step_error_message"]
    assert "[redacted]" in body["message"]
    assert "[redacted]" in body["automatic_step_error_message"]
    assert len(recorded_errors) == 1
    assert "script-secret-123" not in recorded_errors[0]["message"]
CALL_ACTIVITY_PARENT_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_simple_call_parent" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="set" scriptFormat="python"><bpmn:script>number = 21</bpmn:script></bpmn:scriptTask>
    <bpmn:callActivity id="call" calledElement="Process_simple_call_child" />
    <bpmn:scriptTask id="check" scriptFormat="python"><bpmn:script>call_ok = child_result == 42
if not call_ok: raise Exception('call activity FAILED')</bpmn:script></bpmn:scriptTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="set" />
    <bpmn:sequenceFlow id="f2" sourceRef="set" targetRef="call" />
    <bpmn:sequenceFlow id="f3" sourceRef="call" targetRef="check" />
    <bpmn:sequenceFlow id="f4" sourceRef="check" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""
CALL_ACTIVITY_CHILD_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_simple_call_child" isExecutable="true">
    <bpmn:startEvent id="child_start" />
    <bpmn:scriptTask id="calculate" scriptFormat="python"><bpmn:script>child_result = number * 2</bpmn:script></bpmn:scriptTask>
    <bpmn:endEvent id="child_end" />
    <bpmn:sequenceFlow id="child_f1" sourceRef="child_start" targetRef="calculate" />
    <bpmn:sequenceFlow id="child_f2" sourceRef="calculate" targetRef="child_end" />
  </bpmn:process>
</bpmn:definitions>
"""
CALL_ACTIVITY_MAPPED_PARENT_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_mapped_call_parent" isExecutable="true">
    <bpmn:property id="customerName" />
    <bpmn:property id="answer" />
    <bpmn:property id="parentPrivate" />
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="prepare" scriptFormat="python">
      <bpmn:script>customerName = 'Ada'
parentPrivate = 'parent-only'
answer = 'original-answer'</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:callActivity id="call" calledElement="Process_mapped_call_child">
      <bpmn:ioSpecification>
        <bpmn:dataInput id="callPatientName" name="patientName" />
        <bpmn:dataOutput id="callAnswer" name="answer" />
        <bpmn:inputSet id="callInputSet">
          <bpmn:dataInputRefs>callPatientName</bpmn:dataInputRefs>
        </bpmn:inputSet>
        <bpmn:outputSet id="callOutputSet">
          <bpmn:dataOutputRefs>callAnswer</bpmn:dataOutputRefs>
        </bpmn:outputSet>
      </bpmn:ioSpecification>
      <bpmn:dataInputAssociation id="inputCustomerName">
        <bpmn:sourceRef>customerName</bpmn:sourceRef>
        <bpmn:targetRef>callPatientName</bpmn:targetRef>
      </bpmn:dataInputAssociation>
      <bpmn:dataOutputAssociation id="outputAnswer">
        <bpmn:sourceRef>callAnswer</bpmn:sourceRef>
        <bpmn:targetRef>answer</bpmn:targetRef>
      </bpmn:dataOutputAssociation>
    </bpmn:callActivity>
    <bpmn:scriptTask id="verify" scriptFormat="python">
      <bpmn:script>if answer != 'Ada!': raise Exception('Mapped output was not returned')
if parentPrivate != 'parent-only': raise Exception('Parent data was changed')
try:
    childOnly
except NameError:
    child_only_not_returned = True
else:
    child_only_not_returned = False
if not child_only_not_returned: raise Exception('Unmapped child data leaked to parent')</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="prepare" />
    <bpmn:sequenceFlow id="f2" sourceRef="prepare" targetRef="call" />
    <bpmn:sequenceFlow id="f3" sourceRef="call" targetRef="verify" />
    <bpmn:sequenceFlow id="f4" sourceRef="verify" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""
CALL_ACTIVITY_MAPPED_CHILD_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_mapped_call_child" isExecutable="true">
    <bpmn:ioSpecification>
      <bpmn:dataInput id="patientName" name="patientName" />
      <bpmn:dataOutput id="childAnswer" name="answer" />
      <bpmn:inputSet id="childInputSet">
        <bpmn:dataInputRefs>patientName</bpmn:dataInputRefs>
      </bpmn:inputSet>
      <bpmn:outputSet id="childOutputSet">
        <bpmn:dataOutputRefs>childAnswer</bpmn:dataOutputRefs>
      </bpmn:outputSet>
    </bpmn:ioSpecification>
    <bpmn:startEvent id="childStart" />
    <bpmn:scriptTask id="calculate" scriptFormat="python">
      <bpmn:ioSpecification>
        <bpmn:dataInput id="taskPatientName" name="patientName" />
        <bpmn:dataOutput id="taskAnswer" name="answer" />
      </bpmn:ioSpecification>
      <bpmn:script>if patientName != 'Ada': raise Exception('Renamed input was not passed')
try:
    customerName
except NameError:
    pass
else:
    raise Exception('Original parent input name leaked to child')
try:
    parentPrivate
except NameError:
    pass
else:
    raise Exception('Unmapped parent data leaked to child')
childAnswer = patientName + '!'
childOnly = 'child-only'</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:endEvent id="childEnd" />
    <bpmn:sequenceFlow id="childF1" sourceRef="childStart" targetRef="calculate" />
    <bpmn:sequenceFlow id="childF2" sourceRef="calculate" targetRef="childEnd" />
  </bpmn:process>
</bpmn:definitions>
"""


def _seed_actor(
    session,
    tenant_id: str = "tenant-a",
    *,
    username: str = "editor",
    service_id: str = "editor-1",
):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = identity.ensure_tenant(session, tenant_id=tenant_id, slug=tenant_id)
    user = identity.ensure_user(
        session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=service_id,
        email=f"{username}@example.test",
    )
    identity.ensure_membership(session, user, tenant)
    identity.sync_groups(
        session,
        user=user,
        group_identifiers=[f"{tenant_id}:editor"],
        tenant_id=tenant_id,
    )
    ensure_v1_role(session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    session.flush()
    return tenant, user


def test_persisted_workflow_keeps_relationships_and_file_access_after_reload(db_session, tmp_path, monkeypatch):
    """Reload a persisted workflow and its original files without renaming either."""
    from sqlalchemy import text
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel

    identifier = "persisted_approval"
    model_id = f"existing/{identifier}"
    file_name = f"{identifier}.bpmn"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    tenant_id, user_id = tenant.id, user.id
    xml = BPMN.read_text(encoding="utf-8").replace("simple_approval", identifier)
    catalog.save(db_session, path=model_id, file_name=file_name, xml=xml, tenant_id=tenant_id, user_id=user_id)
    instance = workflow.start(db_session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=model_id)
    instance_id, definition_id = instance.id, instance.bpmn_process_definition_id
    disk_file = tmp_path / tenant_id / model_id / file_name
    original_bytes = disk_file.read_bytes()
    assert original_bytes == xml.encode("utf-8")
    db_session.commit()
    db_session.expunge_all()

    instance = db_session.get(ProcessInstanceModel, instance_id)
    definition = db_session.get(BpmnProcessDefinitionModel, definition_id)
    assert instance.bpmn_process_definition_id == definition.id
    assert instance.m8f_tenant_id == definition.m8f_tenant_id == tenant_id
    assert definition.process_model_identifier == model_id
    assert definition.bpmn_identifier == identifier
    task, = workflow.list_pending_tasks(db_session, tenant_id=tenant_id, user_id=user_id)
    workflow.claim(db_session, tenant_id=tenant_id, work_item_id=task.id, user_id=user_id)
    workflow.complete(db_session, tenant_id=tenant_id, work_item_id=task.id, user_id=user_id)
    db_session.refresh(instance)
    assert instance.status == "complete"
    assert catalog.read_model_file(tenant_id=tenant_id, process_model_identifier=model_id, file_name=file_name) == original_bytes
    assert catalog.read_model_file(tenant_id="another-tenant", process_model_identifier=model_id, file_name=file_name) is None
    assert disk_file.read_bytes() == original_bytes
    assert db_session.execute(text("PRAGMA foreign_key_check")).all() == []


def _add_malformed_published_definition(
    session,
    tenant_id: str,
    process_model_identifier: str,
    *,
    bpmn_identifier: str | None = None,
) -> None:
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    catalog.add_process_model(
        {"id": process_model_identifier, "status": catalog.PROCESS_MODEL_STATUS_PUBLISHED},
        tenant_id=tenant_id,
    )
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant_id,
        process_xml_digest=f"malformed:{process_model_identifier}",
        bpmn_identifier=bpmn_identifier or process_model_identifier,
        properties_json={},
    )
    definition.process_model_identifier = process_model_identifier
    definition.source_bpmn_xml = "<bpmn:definitions"
    session.add(definition)
    session.flush()


def test_import_start_claim_complete_persists_status_tasks_and_metadata(db_session, tmp_path, monkeypatch, caplog):
    from m8flow_core.models.process_instance import ProcessInstanceStatus
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from m8flow_core.models.work_item import WorkItemModel

    created: list[str] = []
    completed_tasks: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "m8flow_backend.workflow.record_process_instance_created",
        lambda tenant_id, **_kwargs: created.append(tenant_id),
    )
    monkeypatch.setattr("m8flow_backend.workflow.record_process_instance_active_delta", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("m8flow_backend.workflow.record_process_instance_terminal", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "m8flow_backend.workflow.record_task_completed",
        lambda tenant_id, *, task_type: completed_tasks.append((tenant_id, task_type)),
    )

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    caplog.set_level(logging.INFO, logger="m8flow_backend.workflow")
    tenant, user = _seed_actor(db_session)
    xml = BPMN.read_text(encoding="utf-8")
    catalog.save(
        db_session,
        path="invoices/approval",
        xml=xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="invoices/approval",
    )
    assert instance.status in {
        ProcessInstanceStatus.user_input_required.value,
        ProcessInstanceStatus.running.value,
        "user_input_required",
        "running",
    }
    pending = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    assert pending
    task = pending[0]
    work_item = db_session.get(WorkItemModel, task.id)
    assert work_item is not None
    assert work_item.completed is False
    assert work_item.actual_owner_id is None
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
    db_session.refresh(work_item)
    assert work_item.actual_owner_id == user.id
    assert work_item.task_status == "CLAIMED"
    completed = workflow.complete(
        db_session,
        tenant_id=tenant.id,
        work_item_id=task.id,
        user_id=user.id,
        task_payload={"approval_state": "approved", "amount": 42},
    )
    assert completed.process_instance_id == instance.id
    assert completed.status == instance.status
    db_session.refresh(work_item)
    assert work_item.completed is True
    assert work_item.completed_by_user_id == user.id
    assert work_item.task_status == "COMPLETED"
    rows = db_session.query(ProcessInstanceMetadataModel).filter_by(process_instance_id=instance.id).all()
    keys = {row.key for row in rows}
    assert "approval_state" in keys
    values = {row.key: row.value for row in rows}
    assert values["approval_state"] == "approved"
    assert isinstance(values["amount"], str)
    assert created == [tenant.id]
    assert completed_tasks == [(tenant.id, "UserTask")]
    db_session.refresh(instance)
    if instance.status in {
        ProcessInstanceStatus.complete.value,
        "complete",
    }:
        duration_logs = [
            record
            for record in caplog.records
            if record.getMessage() == "process instance completed"
        ]
        assert duration_logs
        assert duration_logs[-1].process_instance_status == "complete"
        assert duration_logs[-1].duration_seconds >= 0


def test_call_activity_resolves_child_process_within_tenant(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/call-parent",
    )

    assert instance.status == ProcessInstanceStatus.complete.value


def test_call_activity_mapped_io_renames_values_and_keeps_unmapped_data_private(
    db_session, tmp_path, monkeypatch
):
    """Explicit BPMN mappings transfer only selected values across the call boundary."""
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/mapped-call-parent",
        xml=CALL_ACTIVITY_MAPPED_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/mapped-call-child",
        xml=CALL_ACTIVITY_MAPPED_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/mapped-call-parent",
    )

    # Reaching completion means the child received patientName (not the
    # parent's customerName symbol), did not receive parentPrivate, returned
    # only childAnswer as answer, and left the parent's private value intact.
    assert instance.status == ProcessInstanceStatus.complete.value


def test_call_activity_rejects_unsupported_association_transformation_clearly(
    db_session, tmp_path, monkeypatch
):
    """Unsupported association expressions fail as an actionable BPMN validation error."""
    transformation = """        <bpmn:transformation>customerName + ' patient'</bpmn:transformation>
"""
    parent_xml = CALL_ACTIVITY_MAPPED_PARENT_BPMN.replace(
        "      </bpmn:dataInputAssociation>",
        f"{transformation}      </bpmn:dataInputAssociation>",
        1,
    )
    assert transformation in parent_xml

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/unsupported-mapped-call-parent",
        xml=parent_xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/unsupported-mapped-call-child",
        xml=CALL_ACTIVITY_MAPPED_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    with pytest.raises(ApiError) as raised:
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/unsupported-mapped-call-parent",
        )

    assert raised.value.error_code == "validation_error"
    assert raised.value.status_code == 400
    assert "Call activity 'call'" in raised.value.message
    assert "unsupported assignment or transformation" in raised.value.message


def test_call_activity_input_only_mapping_keeps_legacy_output_passthrough(
    db_session, tmp_path, monkeypatch
):
    """An unmapped output direction retains M8Flow's legacy pass-through behavior."""
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    output_association = """      <bpmn:dataOutputAssociation id="outputAnswer">
        <bpmn:sourceRef>callAnswer</bpmn:sourceRef>
        <bpmn:targetRef>answer</bpmn:targetRef>
      </bpmn:dataOutputAssociation>
"""
    assert output_association in CALL_ACTIVITY_MAPPED_PARENT_BPMN
    parent_xml = CALL_ACTIVITY_MAPPED_PARENT_BPMN.replace(output_association, "")
    parent_xml = parent_xml.replace(
        '        <bpmn:dataOutput id="callAnswer" name="answer" />\n', ""
    )
    parent_xml = parent_xml.replace(
        """        <bpmn:outputSet id="callOutputSet">
          <bpmn:dataOutputRefs>callAnswer</bpmn:dataOutputRefs>
        </bpmn:outputSet>
""",
        '        <bpmn:outputSet id="callOutputSet" />\n',
    )
    parent_xml = parent_xml.replace(
        """<bpmn:script>if answer != 'Ada!': raise Exception('Mapped output was not returned')
if parentPrivate != 'parent-only': raise Exception('Parent data was changed')
try:
    childOnly
except NameError:
    child_only_not_returned = True
else:
    child_only_not_returned = False
if not child_only_not_returned: raise Exception('Unmapped child data leaked to parent')</bpmn:script>""",
        """<bpmn:script>if childAnswer != 'Ada!': raise Exception('Legacy output was not passed through')
if answer != 'original-answer': raise Exception('Unmapped call output changed the parent value')
if parentPrivate != 'parent-only': raise Exception('Parent data was changed')</bpmn:script>""",
    )
    assert "Legacy output was not passed through" in parent_xml

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/input-only-call-parent",
        xml=parent_xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/input-only-call-child",
        xml=CALL_ACTIVITY_MAPPED_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/input-only-call-parent",
    )

    # customerName -> patientName is still explicit. Since the call has no
    # output associations, core currently returns all child data to the parent.
    assert instance.status == ProcessInstanceStatus.complete.value


def test_call_activity_output_only_mapping_keeps_legacy_input_passthrough(
    db_session, tmp_path, monkeypatch
):
    """An unmapped input direction retains M8Flow's legacy pass-through behavior."""
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    input_association = """      <bpmn:dataInputAssociation id="inputCustomerName">
        <bpmn:sourceRef>customerName</bpmn:sourceRef>
        <bpmn:targetRef>callPatientName</bpmn:targetRef>
      </bpmn:dataInputAssociation>
"""
    assert input_association in CALL_ACTIVITY_MAPPED_PARENT_BPMN
    parent_xml = CALL_ACTIVITY_MAPPED_PARENT_BPMN.replace(input_association, "")
    parent_xml = parent_xml.replace(
        '        <bpmn:dataInput id="callPatientName" name="patientName" />\n', ""
    )
    parent_xml = parent_xml.replace(
        """        <bpmn:inputSet id="callInputSet">
          <bpmn:dataInputRefs>callPatientName</bpmn:dataInputRefs>
        </bpmn:inputSet>
""",
        '        <bpmn:inputSet id="callInputSet" />\n',
    )
    child_xml = CALL_ACTIVITY_MAPPED_CHILD_BPMN.replace(
        '      <bpmn:dataInput id="patientName" name="patientName" />\n', ""
    ).replace(
        """      <bpmn:inputSet id="childInputSet">
        <bpmn:dataInputRefs>patientName</bpmn:dataInputRefs>
      </bpmn:inputSet>
""",
        "",
    ).replace(
        """<bpmn:script>if patientName != 'Ada': raise Exception('Renamed input was not passed')
try:
    customerName
except NameError:
    pass
else:
    raise Exception('Original parent input name leaked to child')
try:
    parentPrivate
except NameError:
    pass
else:
    raise Exception('Unmapped parent data leaked to child')
childAnswer = patientName + '!'
childOnly = 'child-only'</bpmn:script>""",
        """<bpmn:script>if customerName != 'Ada': raise Exception('Legacy input was not passed through')
if parentPrivate != 'parent-only': raise Exception('Legacy parent data was not passed through')
childAnswer = customerName + '!'
childOnly = 'child-only'</bpmn:script>""",
    )
    assert "Legacy input was not passed through" in child_xml

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/output-only-call-parent",
        xml=parent_xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/output-only-call-child",
        xml=child_xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/output-only-call-parent",
    )

    # With no input associations, all parent data enters the child. The output
    # association still limits values returned to the parent.
    assert instance.status == ProcessInstanceStatus.complete.value


FAILS_AT_START_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_fails_at_start" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="explode" name="Explode" scriptFormat="python">
      <bpmn:script>raise Exception('boom at start')</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="explode" />
    <bpmn:sequenceFlow id="f2" sourceRef="explode" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""


def _failed_start_script_error(process_instance_id: int):
    """Shaped like Spiff's WorkflowTaskException from a failed start: the failed
    task, whose workflow's script engine carries the instance id."""
    exception_type = type(
        "WorkflowTaskException", (RuntimeError,), {"__module__": "SpiffWorkflow.bpmn.exceptions"}
    )
    failure = exception_type("Exception:boom at start")
    engine = SimpleNamespace(_process_instance_id=process_instance_id)
    failure.task = SimpleNamespace(
        id="failed-script-task",
        task_spec=SimpleNamespace(bpmn_name="Explode"),
        workflow=SimpleNamespace(top_workflow=SimpleNamespace(script_engine=engine)),
    )
    return failure


def _not_started_instance(db_session, tenant, user):
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus

    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/fails-at-start",
        process_model_display_name="Fails at start",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.not_started.value,
    )
    db_session.add(instance)
    db_session.flush()
    return instance


@pytest.mark.parametrize("starter_role", ["admin", "user"])
def test_failed_start_recovery_moves_the_instance_to_error(db_session, starter_role):
    """Simulate a failed start that committed only the initial instance. The
    fallback recovery runs on its own session, as in the app after a failed start. A
    starter with only the ``user`` role (start, claim, complete) gets the same
    result: recording the failure needs no rights beyond starting."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.services.authorization import ensure_v1_role

    tenant, starter = _seed_actor(db_session)
    if starter_role == "user":
        starter = identity.ensure_user(
            db_session,
            username="starter",
            service="https://example.test/realms/m8flow",
            service_id="starter-1",
            email="starter@example.test",
        )
        identity.ensure_membership(db_session, starter, tenant)
        ensure_v1_role(db_session, tenant_id=tenant.id, role_name="user", user_ids=(starter.id,))
    instance = _not_started_instance(db_session, tenant, starter)
    # The app commits before the run; the recovery's own session sees committed rows only.
    db_session.commit()

    failed_id = workflow._error_instance_after_failed_start_script(
        tenant_id=tenant.id,
        user_id=starter.id,
        process_model_identifier="examples/fails-at-start",
        exc=_failed_start_script_error(instance.id),
    )

    db_session.expire_all()
    assert failed_id == instance.id
    assert db_session.get(ProcessInstanceModel, instance.id).status == ProcessInstanceStatus.error.value
    errors = workflow.list_instance_errors(db_session, tenant_id=tenant.id, process_instance_id=instance.id)
    assert errors == [("failed-script-task", "Explode: Exception:boom at start")]
    failed_events = (
        db_session.query(ProcessInstanceEventModel)
        .filter_by(process_instance_id=instance.id, event_type="task_failed")
        .all()
    )
    assert [event.task_guid for event in failed_events] == ["failed-script-task"]


def test_installed_core_still_exposes_the_failed_start_instance_id(db_session, tmp_path, monkeypatch):
    """Contract with the installed m8flow-core: the failed start's instance id is
    read from its private ``script_engine._process_instance_id``. If core
    renames it, this fails instead of failed starts quietly staying not_started."""
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/fails-at-start",
        xml=FAILS_AT_START_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    resolved = []
    real_resolve = workflow._failed_task_process_instance_id
    monkeypatch.setattr(
        workflow,
        "_failed_task_process_instance_id",
        lambda task: resolved.append(real_resolve(task)) or resolved[-1],
    )

    with pytest.raises(ApiError):
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/fails-at-start",
        )

    # The full recovery is covered by the super-admin start test below.
    assert resolved and isinstance(resolved[0], int), "core no longer exposes _process_instance_id"


def test_failed_start_recovery_warns_when_the_instance_id_cannot_be_read(db_session, caplog):
    """A core that no longer carries the id leaves the instance not_started;
    that must be logged at WARNING, not skipped silently."""
    tenant, user = _seed_actor(db_session)
    failure = _failed_start_script_error(1)
    failure.task.workflow.top_workflow.script_engine = SimpleNamespace()  # attribute renamed away

    with caplog.at_level("WARNING", logger=workflow.LOGGER.name):
        assert workflow._error_instance_after_failed_start_script(
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/fails-at-start",
            exc=failure,
        ) is None

    assert any(
        record.levelname == "WARNING" and "_process_instance_id" in record.getMessage()
        for record in caplog.records
    )


def test_failed_start_recovery_marks_only_its_own_instance(db_session):
    """A concurrent start of the same model by the same user leaves a newer
    not_started instance. Only the instance the failed task ran in moves to
    Error; another tenant's, model's or user's instance is never touched."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus

    tenant, user = _seed_actor(db_session)
    failed = _not_started_instance(db_session, tenant, user)
    concurrent = _not_started_instance(db_session, tenant, user)
    db_session.commit()

    assert workflow._error_instance_after_failed_start_script(
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/other-model",
        exc=_failed_start_script_error(failed.id),
    ) is None
    assert workflow._error_instance_after_failed_start_script(
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/fails-at-start",
        exc=_failed_start_script_error(failed.id),
    ) == failed.id

    db_session.expire_all()
    assert db_session.get(ProcessInstanceModel, failed.id).status == ProcessInstanceStatus.error.value
    assert (
        db_session.get(ProcessInstanceModel, concurrent.id).status
        == ProcessInstanceStatus.not_started.value
    )


@pytest.mark.parametrize(
    ("status", "started", "change"),
    [("waiting", True, -1), ("error", True, -1), ("error", False, 0), ("not_started", False, 0)],
)
def test_terminating_lowers_the_active_metric_only_after_a_successful_start(
    db_session, monkeypatch, status, started, change
):
    """Only a start that succeeded counted its instance as active, even if it failed later."""
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel, ProcessLifecycleEventType

    tenant, user = _seed_actor(db_session)
    now = datetime.now(UTC)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id, process_model_identifier="examples/any", process_model_display_name="Any",
        process_initiator_id=user.id, status=status, created_at=now, updated_at=now,
    )
    db_session.add(instance)
    if started:
        db_session.flush()
        db_session.add(ProcessInstanceEventModel(
            m8f_tenant_id=tenant.id, process_instance_id=instance.id, user_id=user.id, occurred_at=now,
            event_type=ProcessLifecycleEventType.process_instance_created.value,
        ))
    db_session.commit()
    active = []
    monkeypatch.setattr(workflow, "record_process_instance_active_delta", lambda _tenant, delta: active.append(delta))
    monkeypatch.setattr(workflow, "record_process_instance_terminal", lambda _tenant, *, outcome: active.append(-1))

    workflow.terminate_instance(db_session, tenant_id=tenant.id, process_instance_id=instance.id, user_id=user.id)

    assert sum(active) == change


def test_super_admin_start_failure_in_another_tenant_reaches_error(db_session, tmp_path, monkeypatch):
    """A super-admin starts in a tenant they don't belong to through a temporary
    membership. The host attaches the failure message to core's committed Error
    state without recording another failure event, and restores membership."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.tenant_users import tenant_identifiers_for, user_belongs_to_tenant

    from m8flow_backend.authorization import HostAuthorizationPolicy
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, admin = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/fails-at-start",
        xml=FAILS_AT_START_BPMN,
        tenant_id=tenant.id,
        user_id=admin.id,
    )
    home = identity.ensure_tenant(db_session, tenant_id="home", slug="home")
    root = identity.ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/home",
        service_id="root-1",
        email="root@example.test",
    )
    identity.ensure_membership(db_session, root, home)
    identity.sync_groups(db_session, user=root, group_identifiers=["super-admin"], tenant_id="home")
    db_session.commit()
    assert not user_belongs_to_tenant(root, tenant_identifiers_for(db_session, tenant.id))
    external_user_id_before = root.external_user_id

    # The app installs the host policy, which lets a super-admin act anywhere.
    with workflow.api.authorization_policy_scope(HostAuthorizationPolicy()):
        with pytest.raises(ApiError) as raised:
            workflow.start(
                db_session,
                tenant_id=tenant.id,
                user_id=root.id,
                process_model_identifier="examples/fails-at-start",
            )

    db_session.expire_all()
    failed_id = raised.value.process_instance_id
    assert failed_id is not None
    assert db_session.get(ProcessInstanceModel, failed_id).status == ProcessInstanceStatus.error.value
    assert raised.value.status_code == 422
    assert "boom at start" in raised.value.message
    assert f"Process instance {failed_id} is now in Error." in raised.value.message
    errors = workflow.list_instance_errors(db_session, tenant_id=tenant.id, process_instance_id=failed_id)
    assert len(errors) == 1 and errors[0][1].startswith("Explode: Exception:boom at start")
    failed_events = db_session.query(ProcessInstanceEventModel).filter_by(
        process_instance_id=failed_id, event_type="task_failed"
    ).all()
    assert [event.task_guid for event in failed_events] == [errors[0][0]]
    root = db_session.get(UserModel, root.id)
    assert root.external_user_id == external_user_id_before
    assert not user_belongs_to_tenant(root, tenant_identifiers_for(db_session, tenant.id))


def _cross_tenant_super_admin(db_session, tmp_path, monkeypatch):
    """A tenant with a script-failing model, and a super-admin from another tenant."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, admin = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/fails-at-start",
        xml=FAILS_AT_START_BPMN,
        tenant_id=tenant.id,
        user_id=admin.id,
    )
    home = identity.ensure_tenant(db_session, tenant_id="home", slug="home")
    root = identity.ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/home",
        service_id="root-1",
        email="root@example.test",
    )
    identity.ensure_membership(db_session, root, home)
    identity.sync_groups(db_session, user=root, group_identifiers=["super-admin"], tenant_id="home")
    db_session.commit()
    return tenant, root


@pytest.mark.parametrize("failing_write", ["task_failed event", "error message"])
def test_failed_recovery_write_rolls_back_before_restoring_temporary_membership(
    db_session, tmp_path, monkeypatch, failing_write
):
    """The cross-tenant membership scope commits on entry and exit. If any
    recovery write fails, every recovery write is rolled back before the exit
    commit, so the super-admin's temporary membership is still restored and the
    instance is never left half in Error."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.tenant_users import tenant_identifiers_for, user_belongs_to_tenant
    from sqlalchemy import text

    from m8flow_backend.authorization import HostAuthorizationPolicy
    tenant, root = _cross_tenant_super_admin(db_session, tmp_path, monkeypatch)
    external_user_id_before = root.external_user_id
    # Exercise the fallback when core committed the initial instance but did
    # not independently commit its failure state.
    instance = _not_started_instance(db_session, tenant, root)
    instance_id = instance.id
    db_session.commit()

    if failing_write == "task_failed event":
        real_execute_command = workflow.api.execute_command

        def _execute_command(session, command):
            if getattr(command, "event_type", None) == "task_failed":
                session.execute(text("INSERT INTO no_such_table VALUES (1)"))  # a real database error
            return real_execute_command(session, command)

        monkeypatch.setattr(workflow.api, "execute_command", _execute_command)
    else:

        def _failing_record(*_args, **_kwargs):
            raise RuntimeError("error table unavailable")

        monkeypatch.setattr(workflow, "_record_process_instance_error", _failing_record)

    with workflow.api.authorization_policy_scope(HostAuthorizationPolicy()):
        assert workflow._error_instance_after_failed_start_script(
            tenant_id=tenant.id,
            user_id=root.id,
            process_model_identifier="examples/fails-at-start",
            exc=_failed_start_script_error(instance_id),
        ) is None

    db_session.expire_all()
    root = db_session.get(UserModel, root.id)
    assert root.external_user_id == external_user_id_before
    assert not user_belongs_to_tenant(root, tenant_identifiers_for(db_session, tenant.id))
    (instance,) = db_session.query(ProcessInstanceModel).filter_by(m8f_tenant_id=tenant.id).all()
    assert instance.status == ProcessInstanceStatus.not_started.value
    assert (
        db_session.query(ProcessInstanceEventModel)
        .filter_by(process_instance_id=instance.id, event_type="task_failed")
        .count()
        == 0
    )
    assert workflow.list_instance_errors(db_session, tenant_id=tenant.id, process_instance_id=instance.id) == []


def test_start_failure_message_is_redacted_even_without_an_instance(db_session, tmp_path, monkeypatch):
    """The 422 echoes the Spiff error text, which can carry a secret from a
    script or model. It is redacted whether or not an instance was marked."""
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/fails-at-start",
        xml=FAILS_AT_START_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    spiff_error = type("ValidationException", (RuntimeError,), {"__module__": "SpiffWorkflow.bpmn.parser"})

    def _execute_command(_session, _command):
        raise spiff_error("bad expression token=start-secret-123")

    monkeypatch.setattr(workflow.api, "execute_command", _execute_command)

    with pytest.raises(ApiError) as raised:
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/fails-at-start",
        )

    assert raised.value.status_code == 422
    assert raised.value.process_instance_id is None
    assert "start-secret-123" not in raised.value.message


def test_failing_to_record_a_start_failure_still_reports_the_script_error(
    db_session, tmp_path, monkeypatch
):
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.tenant_users import tenant_identifiers_for, user_belongs_to_tenant

    from m8flow_backend.authorization import HostAuthorizationPolicy
    from m8flow_backend.errors import ApiError

    tenant, user = _cross_tenant_super_admin(db_session, tmp_path, monkeypatch)
    external_user_id_before = user.external_user_id

    def _broken_record(*_args, **_kwargs):
        raise RuntimeError("error table unavailable")

    monkeypatch.setattr(workflow, "_record_process_instance_error", _broken_record)

    with workflow.api.authorization_policy_scope(HostAuthorizationPolicy()):
        with pytest.raises(ApiError) as raised:
            workflow.start(
                db_session,
                tenant_id=tenant.id,
                user_id=user.id,
                process_model_identifier="examples/fails-at-start",
            )

    assert raised.value.status_code == 422
    assert "boom at start" in raised.value.message
    failed_id = raised.value.process_instance_id
    assert failed_id is not None
    db_session.expire_all()
    assert db_session.get(ProcessInstanceModel, failed_id).status == "error"
    assert db_session.query(ProcessInstanceEventModel).filter_by(
        process_instance_id=failed_id, event_type="task_failed"
    ).count() == 1
    user = db_session.get(UserModel, user.id)
    assert user.external_user_id == external_user_id_before
    assert not user_belongs_to_tenant(user, tenant_identifiers_for(db_session, tenant.id))


@pytest.mark.parametrize("last_attempt_fails_a_task", [True, False])
def test_each_error_event_shows_its_own_attempts_failure(db_session, last_attempt_fails_a_task):
    """Error -> retry -> Error with different tasks and messages, then (when the
    last attempt records no task_failed) an Error with no failure of its own.
    Each Error event row shows its own attempt's message, never another
    attempt's, and the banner follows the latest Error. The
    host's script paths record task_failed after the Error event and core's
    service-task path before it; both belong to the same attempt. The rows are
    from before ``created_at`` existed, so they use the whole-second fallback."""
    from datetime import timedelta

    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from sqlalchemy import update

    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    tenant, user = _seed_actor(db_session)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/retried",
        process_model_display_name="Retried",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.error.value,
    )
    db_session.add(instance)
    db_session.flush()
    t0 = datetime(2026, 11, 18, 10, 0, 0, tzinfo=UTC)

    def event(event_type, seconds, task_guid=None):
        row = ProcessInstanceEventModel(
            m8f_tenant_id=tenant.id,
            process_instance_id=instance.id,
            event_type=event_type,
            occurred_at=t0 + timedelta(seconds=seconds),
            task_guid=task_guid,
        )
        db_session.add(row)
        db_session.flush()
        return row.id

    def error_row(task_guid, message, seconds):
        db_session.add(
            ProcessInstanceErrorModel(
                m8f_tenant_id=tenant.id,
                process_instance_id=instance.id,
                task_guid=task_guid,
                message=message,
                created_at_in_seconds=int((t0 + timedelta(seconds=seconds)).timestamp()),
            )
        )
        db_session.flush()
        db_session.execute(update(ProcessInstanceErrorModel).values(created_at=None))

    event("process_instance_created", 0)
    error_row("g-first", "first failure", 10)
    first_failed = event("task_failed", 10, "g-first")  # core: task_failed, then Error
    first_error = event("process_instance_error", 10)
    event("process_instance_retried", 20)
    error_row("g-second", "second failure", 30)
    second_error = event("process_instance_error", 30)
    second_failed = event("task_failed", 30, "g-second")  # host script path: Error, then task_failed
    event("process_instance_retried", 40)
    third_error = None
    if not last_attempt_fails_a_task:
        third_error = event("process_instance_error", 50)  # no task_failed, no message of its own

    rows = workflow.list_instance_events_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )["results"]
    message_by_event = {row["id"]: row["error_message"] for row in rows if row["id"] is not None}
    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    assert message_by_event[first_failed] == "first failure"
    assert message_by_event[first_error] == "first failure"
    assert message_by_event[second_error] == "second failure"
    assert message_by_event[second_failed] == "second failure"
    if last_attempt_fails_a_task:
        assert detail["error_message"] == "second failure"
    else:
        assert message_by_event[third_error] is None
        assert detail["error_message"] is None


def test_same_second_retry_on_the_same_task_keeps_each_attempts_failure(db_session):
    """Error -> retry -> Error inside one second, failing the same task GUID
    both times. Whole-second rows would put the second failure in both
    attempts; the full ``created_at`` keeps each Error on its own message."""
    from datetime import timedelta

    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    tenant, user = _seed_actor(db_session)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/retried-fast",
        process_model_display_name="Retried fast",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.error.value,
    )
    db_session.add(instance)
    db_session.flush()
    t0 = datetime(2026, 11, 18, 10, 0, 0, tzinfo=UTC)

    def at(ms):
        return t0 + timedelta(milliseconds=ms)

    def event(event_type, ms, task_guid=None):
        row = ProcessInstanceEventModel(
            m8f_tenant_id=tenant.id,
            process_instance_id=instance.id,
            event_type=event_type,
            occurred_at=at(ms),
            task_guid=task_guid,
        )
        db_session.add(row)
        db_session.flush()
        return row.id

    def error_row(message, ms):
        db_session.add(
            ProcessInstanceErrorModel(
                m8f_tenant_id=tenant.id,
                process_instance_id=instance.id,
                task_guid="g-same",
                message=message,
                created_at_in_seconds=int(at(ms).timestamp()),
                created_at=at(ms),
            )
        )
        db_session.flush()

    event("process_instance_created", 100)
    error_row("first failure", 200)
    first_failed = event("task_failed", 200, "g-same")
    first_error = event("process_instance_error", 200)
    event("process_instance_retried", 500)
    error_row("second failure", 800)
    second_failed = event("task_failed", 800, "g-same")
    second_error = event("process_instance_error", 800)

    rows = workflow.list_instance_events_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )["results"]
    message_by_event = {row["id"]: row["error_message"] for row in rows if row["id"] is not None}
    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    assert message_by_event[first_failed] == "first failure"
    assert message_by_event[first_error] == "first failure"
    assert message_by_event[second_failed] == "second failure"
    assert message_by_event[second_error] == "second failure"
    assert detail["error_message"] == "second failure"


def test_caught_service_task_error_row_is_not_shown_on_a_completed_instance(db_session):
    """The host records every coded connector failure, since it fails before
    core decides whether a boundary catches it. When one did catch it, the
    instance completes, so its row must not surface as an instance error."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus

    tenant, user = _seed_actor(db_session)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/caught",
        process_model_display_name="Caught",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.complete.value,
    )
    db_session.add(instance)
    db_session.flush()
    workflow._record_process_instance_error(
        db_session,
        tenant_id=tenant.id,
        process_instance_id=instance.id,
        task_guid="g-lookup",
        message="proxy said 404 Not Found",
    )
    db_session.flush()

    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    assert detail["status"] == ProcessInstanceStatus.complete.value
    assert detail["error_message"] is None


def test_caught_service_task_error_is_not_shown_for_a_later_failure(db_session):
    """A boundary caught `lookup`'s connector error, so its row exists but core
    logged no task_failed for it. The run later failed at another task that
    left no message: neither the banner nor the Error event may show the
    caught error as the failure. Once that failure has its
    own message, that one is shown."""
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    tenant, user = _seed_actor(db_session)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/caught-then-failed",
        process_model_display_name="Caught then failed",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.error.value,
    )
    db_session.add(instance)
    db_session.flush()
    workflow._record_process_instance_error(
        db_session,
        tenant_id=tenant.id,
        process_instance_id=instance.id,
        task_guid="g-lookup",
        message="proxy said 404 Not Found",
    )
    for event_type, task_guid in (("task_failed", "g-later"), ("process_instance_error", None)):
        db_session.add(
            ProcessInstanceEventModel(
                m8f_tenant_id=tenant.id,
                process_instance_id=instance.id,
                event_type=event_type,
                occurred_at=datetime.now(UTC),
                task_guid=task_guid,
            )
        )
    db_session.flush()

    def shown_errors():
        detail = workflow.get_instance_detail_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id
        )
        events = workflow.list_instance_events_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id
        )["results"]
        (error_event,) = [e for e in events if e["event_type"] == "process_instance_error"]
        return detail["error_message"], error_event["error_message"]

    assert shown_errors() == (None, None)

    workflow._record_process_instance_error(
        db_session,
        tenant_id=tenant.id,
        process_instance_id=instance.id,
        task_guid="g-later",
        message="later step failed",
    )
    db_session.flush()

    assert shown_errors() == ("later step failed", "later step failed")


def test_instance_detail_drills_into_called_child_process(db_session, tmp_path, monkeypatch):
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="examples/call-parent", xml=CALL_ACTIVITY_PARENT_BPMN, tenant_id=tenant.id, user_id=user.id)
    catalog.save(db_session, path="examples/call-child", xml=CALL_ACTIVITY_CHILD_BPMN, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="examples/call-parent"
    )

    parent = workflow.get_instance_detail_for_designer(db_session, tenant_id=tenant.id, process_instance_id=instance.id)
    call_task = next(t for t in parent["tasks"] if t["bpmn_identifier"] == "call")
    assert call_task["called_process_identifier"] == "Process_simple_call_child"
    assert parent["called_process"] is None
    assert 'id="Process_simple_call_parent"' in parent["bpmn_xml"]

    child = workflow.get_instance_detail_for_designer(
        db_session,
        tenant_id=tenant.id,
        process_instance_id=instance.id,
        bpmn_process_identifier="Process_simple_call_child",
    )
    assert child["called_process"] == {
        "bpmn_process_identifier": "Process_simple_call_child",
        "process_model_identifier": "examples/call-child",
    }
    assert 'id="Process_simple_call_child"' in child["bpmn_xml"]
    states = {t["bpmn_identifier"]: t["state"] for t in child["tasks"]}
    assert states["calculate"] == "COMPLETED"
    assert {"call", "set", "check"}.isdisjoint(states)
    assert not any("::" in identifier for identifier in states)

    # Only a process this instance called: never another model's BPMN.
    with pytest.raises(ApiError) as not_called:
        workflow.get_instance_detail_for_designer(
            db_session,
            tenant_id=tenant.id,
            process_instance_id=instance.id,
            bpmn_process_identifier="Process_simple_call_parent",
        )
    assert not_called.value.status_code == 404


EMBEDDED_SUBPROCESS_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_embedded_sub" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:subProcess id="sub">
      <bpmn:startEvent id="sub_start" />
      <bpmn:scriptTask id="sub_script" scriptFormat="python"><bpmn:script>x = 1</bpmn:script></bpmn:scriptTask>
      <bpmn:userTask id="sub_user" />
      <bpmn:endEvent id="sub_end" />
      <bpmn:sequenceFlow id="s1" sourceRef="sub_start" targetRef="sub_script" />
      <bpmn:sequenceFlow id="s2" sourceRef="sub_script" targetRef="sub_user" />
      <bpmn:sequenceFlow id="s3" sourceRef="sub_user" targetRef="sub_end" />
    </bpmn:subProcess>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="sub" />
    <bpmn:sequenceFlow id="f2" sourceRef="sub" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_instance_detail_reports_steps_inside_an_embedded_subprocess_by_element_id(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="examples/embedded-sub", xml=EMBEDDED_SUBPROCESS_BPMN, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="examples/embedded-sub"
    )

    detail = workflow.get_instance_detail_for_designer(db_session, tenant_id=tenant.id, process_instance_id=instance.id)

    states = {t["bpmn_identifier"]: t["state"] for t in detail["tasks"]}
    assert states["sub_start"] == "COMPLETED"
    assert states["sub_script"] == "COMPLETED"
    assert states["sub_user"] == "READY"
    assert "sub" in states
    assert not any(identifier.startswith("sub::") for identifier in states)


EVENT_SUBPROCESS_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:error id="err" errorCode="boom" />
  <bpmn:process id="Process_event_sub" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:endEvent id="fail"><bpmn:errorEventDefinition errorRef="err" /></bpmn:endEvent>
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fail" />
    <bpmn:subProcess id="on_error" triggeredByEvent="true">
      <bpmn:startEvent id="on_error_start"><bpmn:errorEventDefinition errorRef="err" /></bpmn:startEvent>
      <bpmn:userTask id="on_error_user" />
      <bpmn:endEvent id="on_error_end" />
      <bpmn:sequenceFlow id="e1" sourceRef="on_error_start" targetRef="on_error_user" />
      <bpmn:sequenceFlow id="e2" sourceRef="on_error_user" targetRef="on_error_end" />
    </bpmn:subProcess>
  </bpmn:process>
</bpmn:definitions>
"""

MULTI_INSTANCE_SUBPROCESS_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_mi_sub" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:subProcess id="mi_sub">
      <bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>
      <bpmn:startEvent id="mi_start" />
      <bpmn:userTask id="mi_user" />
      <bpmn:endEvent id="mi_end" />
      <bpmn:sequenceFlow id="m1" sourceRef="mi_start" targetRef="mi_user" />
      <bpmn:sequenceFlow id="m2" sourceRef="mi_user" targetRef="mi_end" />
    </bpmn:subProcess>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="mi_sub" />
    <bpmn:sequenceFlow id="f2" sourceRef="mi_sub" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""


@pytest.mark.parametrize(
    ("xml", "container", "inner_rows"),
    [
        (EVENT_SUBPROCESS_BPMN, "on_error", {("on_error_start", "COMPLETED"): 1, ("on_error_user", "READY"): 1}),
        (MULTI_INSTANCE_SUBPROCESS_BPMN, "mi_sub", {("mi_start", "COMPLETED"): 2, ("mi_user", "READY"): 2}),
    ],
    ids=["event-subprocess", "multi-instance-subprocess"],
)
def test_instance_detail_reports_steps_inside_event_and_multi_instance_subprocesses(
    db_session, tmp_path, monkeypatch, xml, container, inner_rows
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="examples/container", xml=xml, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="examples/container"
    )

    detail = workflow.get_instance_detail_for_designer(db_session, tenant_id=tenant.id, process_instance_id=instance.id)

    rows = [(t["bpmn_identifier"], t["state"]) for t in detail["tasks"]]
    assert {row: rows.count(row) for row in inner_rows} == inner_rows
    assert not any(identifier.startswith(f"{container}::") for identifier, _ in rows)


CALL_CHILD_WITH_SUBPROCESS_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Process_simple_call_child" isExecutable="true">
    <bpmn:startEvent id="child_start" />
    <bpmn:transaction id="child_sub">
      <bpmn:startEvent id="child_sub_start" />
      <bpmn:scriptTask id="calculate" scriptFormat="python"><bpmn:script>child_result = number * 2</bpmn:script></bpmn:scriptTask>
      <bpmn:endEvent id="child_sub_end" />
      <bpmn:sequenceFlow id="cs1" sourceRef="child_sub_start" targetRef="calculate" />
      <bpmn:sequenceFlow id="cs2" sourceRef="calculate" targetRef="child_sub_end" />
    </bpmn:transaction>
    <bpmn:endEvent id="child_end" />
    <bpmn:sequenceFlow id="child_f1" sourceRef="child_start" targetRef="child_sub" />
    <bpmn:sequenceFlow id="child_f2" sourceRef="child_sub" targetRef="child_end" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_called_process_detail_keeps_steps_inside_its_own_containers(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="examples/call-parent", xml=CALL_ACTIVITY_PARENT_BPMN, tenant_id=tenant.id, user_id=user.id)
    catalog.save(db_session, path="examples/call-child", xml=CALL_CHILD_WITH_SUBPROCESS_BPMN, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="examples/call-parent"
    )

    child = workflow.get_instance_detail_for_designer(
        db_session,
        tenant_id=tenant.id,
        process_instance_id=instance.id,
        bpmn_process_identifier="Process_simple_call_child",
    )

    states = {t["bpmn_identifier"]: t["state"] for t in child["tasks"]}
    assert states["child_sub"] == "COMPLETED"
    assert states["calculate"] == "COMPLETED"
    assert {"call", "set", "check"}.isdisjoint(states)


@pytest.mark.parametrize(
    ("value", "is_handler"),
    [("true", True), ("1", True), ("false", False), ("0", False)],
)
def test_compensation_handler_scope_accepts_both_xml_boolean_spellings(value, is_handler):
    """Core treats isForCompensation "true" and "1" alike, so both must map the
    handler's helper-process rows back onto the diagram."""
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<bpmn:process id="P"><bpmn:userTask id="undo" isForCompensation="{value}" /></bpmn:process>'
        "</bpmn:definitions>"
    )

    scopes = workflow._diagram_task_scopes(xml)

    assert ("__m8f_compensation_undo" in scopes) is is_handler
    assert workflow._unqualified_identifier("__m8f_compensation_undo::undo", scopes) == (
        "undo" if is_handler else "__m8f_compensation_undo::undo"
    )


def test_call_activity_selects_latest_revision_when_deduplicating_child_definitions(
    db_session, tmp_path, monkeypatch
):
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN.replace("child_result == 42", "child_result == 63"),
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    revised_child = CALL_ACTIVITY_CHILD_BPMN.replace("child_result = number * 2", "child_result = number * 3")
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=revised_child,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    status_lookups = []
    process_model_status = catalog.process_model_status

    def track_process_model_status(*, tenant_id, process_model_identifier):
        status_lookups.append(process_model_identifier)
        return process_model_status(
            tenant_id=tenant_id,
            process_model_identifier=process_model_identifier,
        )

    monkeypatch.setattr(catalog, "process_model_status", track_process_model_status)

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/call-parent",
    )

    assert instance.status == ProcessInstanceStatus.complete.value
    assert status_lookups.count("examples/call-child") == 1


def test_call_activity_reports_unavailable_publication_status_for_matching_child(
    db_session, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from m8flow_core.errors import CallActivityResolutionError
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    lookups = []

    def unavailable_status(*, tenant_id, process_model_identifier):
        lookups.append(process_model_identifier)
        raise ApiError("invalid_process_model", "Catalog metadata unavailable", 404)

    monkeypatch.setattr(catalog, "process_model_status", unavailable_status)
    resolver = workflow._call_activity_resolver(db_session)

    with pytest.raises(CallActivityResolutionError, match="Could not determine publication status"):
        resolver(
            SimpleNamespace(
                tenant_id=tenant.id,
                called_element="Process_simple_call_child",
            )
        )

    assert lookups == ["examples/call-child"]


def test_call_activity_resolver_scans_many_definitions_once_and_selects_latest_revision(
    db_session, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from defusedxml import ElementTree
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, _user = _seed_actor(db_session)
    child_model = "examples/call-child"
    revision_count = 15
    unrelated_model_count = 10
    all_xml = []

    catalog.add_process_model(
        {"id": child_model, "status": catalog.PROCESS_MODEL_STATUS_PUBLISHED},
        tenant_id=tenant.id,
    )
    for revision in range(revision_count):
        child_xml = CALL_ACTIVITY_CHILD_BPMN.replace(
            "child_result = number * 2", f"child_result = number * {revision + 1}"
        )
        all_xml.append(child_xml)
        definition = BpmnProcessDefinitionModel(
            m8f_tenant_id=tenant.id,
            process_xml_digest=f"stress-child-revision-{revision}",
            bpmn_identifier=child_model,
            properties_json={},
            created_at=datetime(2026, 1, 1, 0, 0, revision, tzinfo=UTC),
        )
        definition.source_bpmn_xml = child_xml
        db_session.add(definition)

    for index in range(unrelated_model_count):
        model_identifier = f"examples/unrelated-{index}"
        catalog.add_process_model(
            {"id": model_identifier, "status": catalog.PROCESS_MODEL_STATUS_PUBLISHED},
            tenant_id=tenant.id,
        )
        unrelated_xml = CALL_ACTIVITY_CHILD_BPMN.replace(
            "Process_simple_call_child", f"Process_unrelated_{index}"
        )
        all_xml.append(unrelated_xml)
        definition = BpmnProcessDefinitionModel(
            m8f_tenant_id=tenant.id,
            process_xml_digest=f"stress-unrelated-{index}",
            bpmn_identifier=model_identifier,
            properties_json={},
            created_at=datetime(2026, 1, 1, 0, 1, index, tzinfo=UTC),
        )
        definition.source_bpmn_xml = unrelated_xml
        db_session.add(definition)
    db_session.flush()

    parse_calls = []
    original_fromstring = ElementTree.fromstring

    def count_parse(xml, *args, **kwargs):
        parse_calls.append(xml)
        return original_fromstring(xml, *args, **kwargs)

    monkeypatch.setattr(ElementTree, "fromstring", count_parse)
    resolver = workflow._call_activity_resolver(db_session)
    resolved = resolver(
        SimpleNamespace(tenant_id=tenant.id, called_element="Process_simple_call_child")
    )

    assert len(parse_calls) == revision_count + unrelated_model_count
    assert resolved.bpmn_xml == all_xml[revision_count - 1]

    cached_resolution = resolver(
        SimpleNamespace(tenant_id=tenant.id, called_element="Process_simple_call_child")
    )
    assert len(parse_calls) == revision_count + unrelated_model_count
    assert cached_resolution.bpmn_xml == all_xml[revision_count - 1]

    new_revision_xml = CALL_ACTIVITY_CHILD_BPMN.replace(
        "child_result = number * 2", "child_result = number * 100"
    )
    new_revision = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant.id,
        process_xml_digest="stress-child-revision-newest",
        bpmn_identifier=child_model,
        properties_json={},
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    new_revision.source_bpmn_xml = new_revision_xml
    db_session.add(new_revision)
    db_session.flush()
    parse_calls.clear()

    refreshed_resolution = resolver(
        SimpleNamespace(tenant_id=tenant.id, called_element="Process_simple_call_child")
    )
    assert len(parse_calls) == revision_count + unrelated_model_count + 1
    assert refreshed_resolution.bpmn_xml == new_revision_xml


def test_catalog_save_accepts_call_activity_without_resolving_child_at_import_time(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)

    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    assert catalog.read_primary_bpmn(
        tenant_id=tenant.id,
        process_model_identifier="examples/call-parent",
    ) is not None


def test_call_activity_rejects_ambiguous_published_child_processes(db_session, tmp_path, monkeypatch):
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child-a",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    second_child = CALL_ACTIVITY_CHILD_BPMN.replace(
        "child_result = number * 2", "child_result = number + 21"
    )
    catalog.save(
        db_session,
        path="examples/call-child-b",
        xml=second_child,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    with pytest.raises(ApiError) as error:
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/call-parent",
        )

    assert error.value.error_code == "validation_error"
    assert "More than one published child process" in str(error.value)
    assert "Process_simple_call_child" in str(error.value)


def test_call_activity_rejects_unpublished_child_process(db_session, tmp_path, monkeypatch):
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.add_process_model(
        {"id": "examples/call-child", "status": catalog.PROCESS_MODEL_STATUS_DRAFT},
        tenant_id=tenant.id,
    )

    with pytest.raises(ApiError) as error:
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/call-parent",
        )

    assert error.value.error_code == "validation_error"
    assert "No published child process" in str(error.value)
    assert "Process_simple_call_child" in str(error.value)


def test_call_activity_logs_malformed_stored_definition_and_resolves_valid_child(
    db_session, tmp_path, monkeypatch, caplog
):
    from m8flow_core.models.process_instance import ProcessInstanceStatus

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    _add_malformed_published_definition(
        db_session,
        tenant.id,
        "examples/broken-child",
        bpmn_identifier="Broken_child_definition",
    )
    caplog.set_level(logging.WARNING, logger="m8flow_backend.workflow")

    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="examples/call-parent",
    )

    assert instance.status == ProcessInstanceStatus.complete.value
    warning = next(
        record
        for record in caplog.records
        if record.name == "m8flow_backend.workflow" and "could not be parsed" in record.getMessage()
    )
    assert "Broken_child_definition" in warning.getMessage()
    assert "examples/broken-child" in warning.getMessage()
    assert warning.bpmn_identifier == "Broken_child_definition"
    assert warning.process_model_identifier == "examples/broken-child"


def test_call_activity_reports_malformed_published_definitions_when_child_cannot_be_confirmed(
    db_session, tmp_path, monkeypatch
):
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    _add_malformed_published_definition(db_session, tenant.id, "examples/broken-child")

    with pytest.raises(ApiError) as error:
        workflow.start(
            db_session,
            tenant_id=tenant.id,
            user_id=user.id,
            process_model_identifier="examples/call-parent",
        )

    assert error.value.error_code == "validation_error"
    assert "published BPMN definitions could not be parsed" in str(error.value)
    assert "examples/broken-child" in str(error.value)


def test_call_activity_does_not_resolve_child_from_another_tenant(db_session, tmp_path, monkeypatch):
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    parent_tenant, parent_user = _seed_actor(db_session, tenant_id="tenant-parent")
    child_tenant, child_user = _seed_actor(
        db_session, tenant_id="tenant-child", username="child-editor", service_id="child-editor-1"
    )
    catalog.save(
        db_session,
        path="examples/call-parent",
        xml=CALL_ACTIVITY_PARENT_BPMN,
        tenant_id=parent_tenant.id,
        user_id=parent_user.id,
    )
    catalog.save(
        db_session,
        path="examples/call-child",
        xml=CALL_ACTIVITY_CHILD_BPMN,
        tenant_id=child_tenant.id,
        user_id=child_user.id,
    )

    with pytest.raises(ApiError) as error:
        workflow.start(
            db_session,
            tenant_id=parent_tenant.id,
            user_id=parent_user.id,
            process_model_identifier="examples/call-parent",
        )

    assert error.value.error_code == "validation_error"
    assert "tenant-parent" in str(error.value)


def test_bpmn_import_persists_existing_model_dmn_source(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session, tenant_id="tenant-dmn")
    model_id = "invoices/dmn-approval"
    model_dir = tmp_path / tenant.id / model_id
    model_dir.mkdir(parents=True)
    dmn_xml = catalog.default_dmn_xml(decision_id="approval_route")
    (model_dir / "approval-route.dmn").write_text(dmn_xml, encoding="utf-8")

    catalog.save(
        db_session,
        path=model_id,
        xml=BPMN.read_text(encoding="utf-8"),
        tenant_id=tenant.id,
        user_id=user.id,
        file_name="approval.bpmn",
    )

    definition = (
        db_session.query(BpmnProcessDefinitionModel)
        .filter_by(m8f_tenant_id=tenant.id)
        .one()
    )
    assert definition.source_dmn_xml == dmn_xml


_DECISION_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="decide" isExecutable="true">
    <bpmn:startEvent id="StartEvent_1"><bpmn:outgoing>Flow_1</bpmn:outgoing></bpmn:startEvent>
    <bpmn:businessRuleTask id="Decide">
      <bpmn:extensionElements>
        <spiffworkflow:calledDecisionId>approval_route</spiffworkflow:calledDecisionId>
      </bpmn:extensionElements>
      <bpmn:incoming>Flow_1</bpmn:incoming>
      <bpmn:outgoing>Flow_2</bpmn:outgoing>
    </bpmn:businessRuleTask>
    <bpmn:endEvent id="EndEvent_1"><bpmn:incoming>Flow_2</bpmn:incoming></bpmn:endEvent>
    <bpmn:sequenceFlow id="Flow_1" sourceRef="StartEvent_1" targetRef="Decide" />
    <bpmn:sequenceFlow id="Flow_2" sourceRef="Decide" targetRef="EndEvent_1" />
  </bpmn:process>
</bpmn:definitions>
"""


def _decision_dmn(decision_id: str) -> str:
    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="Definitions_1" name="{decision_id}" namespace="https://m8flow.example/dmn">
  <decision id="{decision_id}" name="{decision_id}">
    <decisionTable id="DecisionTable_1">
      <input id="Input_1"><inputExpression id="InputExpression_1" typeRef="integer"><text>1</text></inputExpression></input>
      <output id="Output_1" name="route" typeRef="string" />
      <rule id="Rule_1">
        <inputEntry id="InputEntry_1"><text>1</text></inputEntry>
        <outputEntry id="OutputEntry_1"><text>"{decision_id}"</text></outputEntry>
      </rule>
    </decisionTable>
  </decision>
</definitions>
"""


def _seed_two_dmn_model(tmp_path, tenant_id: str, model_id: str) -> str:
    """Model whose business rule task calls the decision in the second DMN file
    by name; the first one ("a-other.dmn") is unrelated."""
    model_dir = tmp_path / tenant_id / model_id
    model_dir.mkdir(parents=True)
    (model_dir / "a-other.dmn").write_text(_decision_dmn("other_decision"), encoding="utf-8")
    called_dmn = _decision_dmn("approval_route")
    (model_dir / "route.dmn").write_text(called_dmn, encoding="utf-8")
    return called_dmn


@pytest.mark.parametrize("correlation_key", [None, " Order 123 "])
def test_versioned_collaboration_dispatches_selected_participant(db_session, monkeypatch, correlation_key):
    from m8flow_backend.catalog import versions

    tenant, user = _seed_actor(db_session)
    model_id = "orders/collaboration"
    contents = versions.snapshot(
        {"orders.bpmn": BPMN.with_name("order-fulfilment-collaboration.bpmn").read_bytes()},
        "orders.bpmn", "Order",
    )
    model = versions.initialize(
        db_session, tenant.id, model_id, contents, display_name="Orders", status="published",
    )
    db_session.commit()
    entry = versions.release(db_session, model, 1)
    definition = Mock(return_value=73)
    command = Mock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
    command.collaboration_correlation_key = None  # Advertise the newer core command contract.
    execute = Mock(return_value=SimpleNamespace(id=99))
    monkeypatch.setattr(workflow, "_published_definition_id", definition)
    monkeypatch.setattr(workflow.api, "InitializeProcessInstanceFromDefinitionCommand", command)
    monkeypatch.setattr(workflow.api, "execute_command", execute)
    monkeypatch.setattr(workflow, "_emit_external_form_requests", Mock())

    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model_id,
        bpmn_process_id="Fulfilment", collaboration_correlation_key=correlation_key,
    )

    assert instance.id == 99
    assert instance.process_model_display_name == "Orders"
    definition.assert_called_once_with(db_session, entry, user_id=user.id)
    assert command.call_args.kwargs["bpmn_process_id"] == "Fulfilment"
    assert command.call_args.kwargs["process_version"] == 1
    assert command.call_args.kwargs["bpmn_process_definition_id"] == 73
    if correlation_key is None:
        assert "collaboration_correlation_key" not in command.call_args.kwargs
    else:
        assert command.call_args.kwargs["collaboration_correlation_key"] == correlation_key
    execute.assert_called_once()
    assert execute.call_args.args[0] is db_session
    assert execute.call_args.args[1].bpmn_process_id == "Fulfilment"


def test_versioned_dmn_only_publish_keeps_previous_definition(db_session, tmp_path, monkeypatch):
    from m8flow_backend.catalog import versioned

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    model_id = "invoices/decide"
    first_dmn = _decision_dmn("approval_route")
    second_dmn = first_dmn.replace('"approval_route"</text>', '"second"</text>')
    model = versioned.create(
        db_session, tenant.id, model_id, name="Decide",
        files={"decide.bpmn": _DECISION_BPMN.encode(), "route.dmn": first_dmn.encode()},
    )
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.commit()

    def start():
        return workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model_id)

    first = start()
    db_session.commit()
    versioned.write_file(model, "route.dmn", second_dmn.encode())
    db_session.commit()
    assert start().bpmn_process_definition_id == first.bpmn_process_definition_id
    db_session.commit()
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.commit()
    second = start()
    assert second.bpmn_process_definition.source_dmn_xml == second_dmn
    assert first.bpmn_process_definition.source_dmn_xml == first_dmn


@pytest.mark.parametrize("isolation", ["model", "release", "tenant"])
def test_versioned_collaboration_messages_stay_in_the_sender_deployment(db_session, tmp_path, monkeypatch, isolation):
    from m8flow_backend.catalog import versioned

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    source = BPMN.with_name("order-fulfilment-collaboration.bpmn").read_bytes()
    original_model = versioned.create(
        db_session, tenant.id, "orders/original", name="Original", files={"orders.bpmn": source},
    )
    versioned.publish(db_session, original_model, user_id=user.id, username=user.username)
    db_session.commit()

    def start(model, actor, participant):
        return workflow.start(
            db_session, tenant_id=model.m8f_tenant_id, user_id=actor.id,
            process_model_identifier=model.model_id, bpmn_process_id=participant,
            collaboration_correlation_key="shared-order",
            submission_metadata={"start_fulfilment": False},
        )

    def finish(instance, actor):
        item = next(
            item for item in workflow.list_pending_tasks(
                db_session, tenant_id=instance.m8f_tenant_id, user_id=actor.id,
            ) if item.process_instance_id == instance.id
        )
        workflow.claim(db_session, tenant_id=instance.m8f_tenant_id, work_item_id=item.id, user_id=actor.id)
        workflow.complete(db_session, tenant_id=instance.m8f_tenant_id, work_item_id=item.id, user_id=actor.id)
        db_session.commit()

    receiver = start(original_model, user, "Fulfilment")
    db_session.commit()
    finish(receiver, user)
    sender = start(original_model, user, "Order")
    db_session.commit()
    original_definition_id = sender.bpmn_process_definition_id
    other_user = user
    if isolation == "release":
        versioned.write_file(original_model, "notes.json", b'{"release": 2}')
        other_model = original_model
    else:
        other_tenant = tenant
        if isolation == "tenant":
            other_tenant, other_user = _seed_actor(
                db_session, "tenant-b", username="other-editor", service_id="other-editor",
            )
        other_model = versioned.create(
            db_session, other_tenant.id, "orders/copy", name="Copy", files={"orders.bpmn": source},
        )
    versioned.publish(db_session, other_model, user_id=other_user.id, username=other_user.username)
    db_session.commit()
    unrelated = start(other_model, other_user, "Fulfilment")
    db_session.commit()
    assert unrelated.bpmn_process_definition_id != original_definition_id
    assert unrelated.bpmn_process_definition.source_bpmn_xml == source.decode()
    finish(unrelated, other_user)
    assert unrelated.status == receiver.status == "waiting"
    finish(sender, user)

    assert workflow.run_due(db_session, tenant_id=tenant.id, now=datetime.now(UTC)) == 1
    db_session.commit()
    db_session.expire_all()
    assert sender.status == receiver.status == "complete"
    assert sender.bpmn_process_definition_id == receiver.bpmn_process_definition_id == original_definition_id
    assert unrelated.status == "waiting"


@pytest.mark.parametrize("key", sorted(
    path.parent.name for path in (
        Path(__file__).resolve().parents[5] / "m8flow-designer/e2e/seed/catalog/templates"
    ).glob("*/paths.json")
))
def test_seed_models_publish_with_released_core(db_session, tmp_path, monkeypatch, key):
    from m8flow_backend.catalog import versioned

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    folder = Path(__file__).resolve().parents[5] / "m8flow-designer/e2e/seed/catalog/templates" / key
    files = {path.name: path.read_bytes() for path in folder.iterdir() if path.name != "paths.json"}
    model = versioned.create(db_session, tenant.id, f"e2e-seed-catalog/{key}", name=key, files=files)
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    assert model.latest_version == 1
    assert model.status == "published"


@pytest.mark.parametrize("case_id", ["CMP-01", "CMP-02", "CMP-03", "CMP-04"])
def test_seed_complaint_signal_paths_complete_with_released_core(db_session, tmp_path, monkeypatch, case_id):
    from copy import deepcopy

    from m8flow_core.models.task import TaskModel
    from m8flow_backend.catalog import versioned

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    identity.sync_groups(
        db_session, user=user, tenant_id=tenant.id,
        group_identifiers=[f"{tenant.id}:{role}" for role in ("editor", "submitter", "reviewer", "tenant-admin")],
    )
    identity.sync_lane_groups(
        db_session, user=user, tenant_id=tenant.id,
        lane_group_identifiers=["Submitters", "Approvers", "Administrators"],
    )
    folder = Path(__file__).resolve().parents[5] / "m8flow-designer/e2e/seed/catalog/templates/customer-complaint"
    case = next(row for row in json.loads((folder / "paths.json").read_text())["paths"] if row["id"] == case_id)
    answers = deepcopy(case["answers"])
    files = {path.name: path.read_bytes() for path in folder.iterdir() if path.name != "paths.json"}
    model = versioned.create(db_session, tenant.id, "complaints/signals", name="Complaints", files=files)
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model.model_id,
    )
    for _ in range(20):
        db_session.refresh(instance)
        if instance.status == "complete":
            break
        pending = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
        assert len(pending) == 1, (instance.status, [task.task_name for task in pending])
        task, = pending
        # Standard-loop work items expose their generated child suffix.
        identifier = task.task_name.removesuffix(" [child]")
        payload = answers.get(identifier, {})
        if isinstance(payload, list):
            payload = payload.pop(0)
        workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
        workflow.complete(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id, task_payload=payload)
    assert instance.status == "complete"
    completed = {
        task.task_definition.properties_json.get("__m8f_task_identifier", task.task_definition.bpmn_identifier)
        for task in db_session.query(TaskModel).filter_by(process_instance_id=instance.id, state="COMPLETED")
    }
    assert set(case.get("expect_completed", [])) <= completed
    assert not set(case.get("expect_not_reached", [])) & completed


def test_versioned_timer_jobs_change_only_on_publish(db_session, tmp_path, monkeypatch):
    from datetime import UTC, timedelta

    from m8flow_backend.catalog import versioned
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = catalog.default_bpmn_xml(process_id="timer").replace(
        "<bpmn:outgoing>Flow_1</bpmn:outgoing>",
        '<bpmn:outgoing>Flow_1</bpmn:outgoing><bpmn:timerEventDefinition>'
        '<bpmn:timeDuration>"PT1H"</bpmn:timeDuration></bpmn:timerEventDefinition>',
        1,
    )
    model = versioned.create(
        db_session, tenant.id, "invoices/timer", name="Timer", files={"timer.bpmn": xml.encode()},
    )

    def jobs():
        return db_session.query(SchedulerJobModel).filter_by(m8f_tenant_id=tenant.id, job_type="timer_start").all()

    assert jobs() == []
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    first_job, = jobs()
    previous = first_job.bpmn_process_definition_id
    second_xml = xml.replace("PT1H", "PT2H").replace('name="Task"', 'name="Second task"')
    versioned.write_file(model, "timer.bpmn", second_xml.encode())
    assert [job.bpmn_process_definition_id for job in jobs()] == [previous]
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    second_job, = jobs()
    assert second_job.bpmn_process_definition_id != previous
    versioned.set_status(db_session, model, "paused", user_id=user.id, username=user.username)
    assert jobs() == []
    versioned.set_status(db_session, model, "published", user_id=user.id, username=user.username)
    assert [job.bpmn_process_definition_id for job in jobs()] == [second_job.bpmn_process_definition_id]
    scheduled, = jobs()
    db_session.commit()
    due = scheduled.run_at.replace(tzinfo=UTC) + timedelta(seconds=1)
    assert workflow.run_due(db_session, tenant_id=tenant.id, now=due) == 1
    # Core 1.1 persists a separate immediately-due occurrence job. The first
    # poll materializes that occurrence; the next poll starts the instance.
    assert workflow.run_due(
        db_session,
        tenant_id=tenant.id,
        now=due + timedelta(seconds=1),
        worker_id="versioned-timer-test",
    ) == 1
    instance = db_session.query(ProcessInstanceModel).filter_by(
        m8f_tenant_id=tenant.id, process_model_identifier=model.model_id,
    ).one()
    assert instance.bpmn_version_control_identifier.endswith(":2")
    assert 'name="Second task"' in instance.bpmn_process_definition.source_bpmn_xml


def test_versioned_concurrent_publishes_create_one_release(db_session, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy.orm import Session
    from m8flow_backend.catalog import versioned, versions
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    model = versioned.create(
        db_session, tenant.id, "invoices/concurrent", name="Concurrent",
        files={"concurrent.bpmn": catalog.default_bpmn_xml(process_id="concurrent").encode()},
    )
    tenant_id, user_id, username = tenant.id, user.id, user.username
    model_id, expected = model.model_id, model.working_revision
    engine = db_session.get_bind()
    db_session.commit()
    ready = Barrier(2, timeout=5)

    def publish():
        with Session(engine, autoflush=False) as session:
            ready.wait()
            try:
                locked = versioned.for_write(session, tenant_id, model_id, expected=expected)
                versioned.publish(session, locked, user_id=user_id, username=username)
                session.commit()
                return "published"
            except ApiError as error:
                return error.error_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(lambda _: publish(), range(2))) == ["published", "stale_working_revision"]
    db_session.refresh(model)
    assert [entry.version for entry in versions.model_releases(db_session, model)] == [1]


def test_versioned_instances_keep_their_form_and_called_process(db_session, tmp_path, monkeypatch):
    from m8flow_backend import human_task
    from m8flow_backend.catalog import versioned
    from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    child_xml = CALL_ACTIVITY_CHILD_BPMN.replace(
        'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"',
        'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"',
    )
    child_xml = child_xml.replace(
        '<bpmn:scriptTask id="calculate" scriptFormat="python"><bpmn:script>child_result = number * 2</bpmn:script></bpmn:scriptTask>',
        '<bpmn:userTask id="calculate" name="Child Review"><bpmn:extensionElements>'
        '<spiffworkflow:properties><spiffworkflow:property name="formJsonSchemaFilename" value="child-schema.json"/>'
        '</spiffworkflow:properties></bpmn:extensionElements></bpmn:userTask>',
    )
    assert "formJsonSchemaFilename" in child_xml
    child = versioned.create(
        db_session, tenant.id, "examples/call-child", name="Child",
        files={"child.bpmn": child_xml.encode(), "child-schema.json": b'{"title":"First","type":"object"}'},
    )
    parent = versioned.create(
        db_session, tenant.id, "examples/call-parent", name="Parent",
        files={"parent.bpmn": CALL_ACTIVITY_PARENT_BPMN.encode()},
    )
    for model in (child, parent):
        versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.commit()

    def start():
        instance = workflow.start(
            db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=parent.model_id,
        )
        db_session.commit()
        return instance

    def form(instance):
        return human_task.form_schema_for_task(db_session, tenant_id=tenant.id, work_item=instance.work_items[0])["schema"]

    original = start()
    assert form(original)["title"] == "First"
    versioned.write_file(child, "child.bpmn", child_xml.replace("child-schema.json", "second-schema.json").encode())
    versioned.remove_file(child, "child-schema.json")
    versioned.write_file(child, "second-schema.json", b'{"title":"Second","type":"object"}')
    db_session.commit()
    assert form(start())["title"] == "First"
    versioned.publish(db_session, child, user_id=user.id, username=user.username)
    db_session.commit()
    assert form(start())["title"] == "Second"
    assert form(original)["title"] == "First"

    recorded = db_session.get(ProcessInstanceCalledReleases, (tenant.id, original.id))
    process_id, = recorded.releases
    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=original.id, bpmn_process_identifier=process_id,
    )
    assert "child-schema.json" in detail["bpmn_xml"]

    from m8flow_core import api, message_upgrade

    def reindex(session, tenant_id, *, call_activity_resolver):
        assert session is db_session
        assert tenant_id == tenant.id
        definition = call_activity_resolver(
            api.CallActivityContext(tenant_id, process_id, original.id, original.bpmn_process_definition_id)
        )
        assert definition.process_id == process_id
        assert definition.bpmn_xml == child_xml
        return 1

    monkeypatch.setattr(message_upgrade, "reindex_message_subscriptions", reindex)
    assert workflow.recover_message_subscriptions(db_session, tenant_id=tenant.id) == 1

    recorded.releases = {process_id: {"file_name": "child.bpmn"}}
    db_session.commit()
    with pytest.raises(ApiError) as bad_form:
        form(original)
    assert (bad_form.value.status_code, bad_form.value.error_code) == (409, "called_release_unavailable")
    with pytest.raises(ApiError) as bad_diagram:
        workflow.get_instance_detail_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=original.id, bpmn_process_identifier=process_id,
        )
    assert (bad_diagram.value.status_code, bad_diagram.value.error_code) == (409, "called_release_unavailable")


@pytest.mark.parametrize("invalid_releases", [
    [],
    {"child": None},
    {"child": {"model_id": "examples/child", "reference": 1, "file_name": "child.bpmn"}},
    {"child": {"model_id": "examples/child", "reference": f"{'f' * 32}:9999999999", "file_name": "child.bpmn"}},
])
def test_called_release_lookup_rejects_malformed_persisted_pins(db_session, invalid_releases):
    from m8flow_backend.models.process_model_version import ProcessInstanceCalledReleases

    db_session.add(ProcessInstanceCalledReleases(m8f_tenant_id="t1", process_instance_id=42, releases=invalid_releases))
    db_session.commit()
    with pytest.raises(ApiError) as unavailable:
        workflow.called_release_file(db_session, tenant_id="t1", instance_id=42, process_id="child")
    assert (unavailable.value.status_code, unavailable.value.error_code) == (409, "called_release_unavailable")


def test_start_runs_the_dmn_the_business_rule_task_calls(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session, tenant_id="tenant-dmn-pick")
    model_id = "invoices/decide"
    called_dmn = _seed_two_dmn_model(tmp_path, tenant.id, model_id)

    catalog.save(
        db_session, path=model_id, xml=_DECISION_BPMN, tenant_id=tenant.id, user_id=user.id, file_name="decide.bpmn"
    )
    definition = db_session.query(BpmnProcessDefinitionModel).filter_by(m8f_tenant_id=tenant.id).one()
    assert definition.source_dmn_xml == called_dmn

    instance = workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model_id)
    assert instance.status == "complete"


def test_start_replaces_a_stored_dmn_that_is_not_the_called_one(db_session, tmp_path, monkeypatch):
    """A definition imported before the fix keeps the wrong DMN; Start must run
    the model's called DMN as it is on disk, not that stale copy."""
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session, tenant_id="tenant-dmn-stale")
    model_id = "invoices/decide"
    called_dmn = _seed_two_dmn_model(tmp_path, tenant.id, model_id)
    catalog.save(
        db_session, path=model_id, xml=_DECISION_BPMN, tenant_id=tenant.id, user_id=user.id, file_name="decide.bpmn"
    )
    definition = db_session.query(BpmnProcessDefinitionModel).filter_by(m8f_tenant_id=tenant.id).one()
    definition.source_dmn_xml = _decision_dmn("other_decision")
    db_session.flush()

    instance = workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model_id)

    assert instance.status == "complete"
    db_session.refresh(definition)
    assert definition.source_dmn_xml == called_dmn


def test_adding_an_unrelated_dmn_keeps_the_called_one(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session, tenant_id="tenant-dmn-add")
    model_id = "invoices/decide"
    model_dir = tmp_path / tenant.id / model_id
    model_dir.mkdir(parents=True)
    called_dmn = _decision_dmn("approval_route")
    (model_dir / "route.dmn").write_text(called_dmn, encoding="utf-8")
    catalog.save(
        db_session, path=model_id, xml=_DECISION_BPMN, tenant_id=tenant.id, user_id=user.id, file_name="decide.bpmn"
    )
    catalog._write_process_model_json(tenant.id, model_id, {"primary_file_name": "decide.bpmn"})

    catalog.create_model_file(
        db_session,
        tenant_id=tenant.id,
        process_model_identifier=model_id,
        file_name="a-other.dmn",
        content=None,
        user_id=user.id,
    )

    definition = db_session.query(BpmnProcessDefinitionModel).filter_by(m8f_tenant_id=tenant.id).one()
    assert definition.source_dmn_xml == called_dmn


def test_model_files_list_the_decision_id_a_business_rule_task_calls(tmp_path, monkeypatch):
    """The designer's decision dropdown writes this id, not the file name, into
    calledDecisionId -- a file name fails Start with "No DMN Diagram"."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    _seed_two_dmn_model(tmp_path, "tenant-dmn-list", "invoices/decide")
    (tmp_path / "tenant-dmn-list" / "invoices/decide" / "decide.bpmn").write_text(_DECISION_BPMN, encoding="utf-8")

    files = {f["name"]: f for f in catalog.list_model_files(tenant_id="tenant-dmn-list", process_model_identifier="invoices/decide")}

    assert files["route.dmn"]["decision_id"] == "approval_route"
    assert files["a-other.dmn"]["decision_id"] == "other_decision"
    assert "decision_id" not in files["decide.bpmn"]


def test_reconcile_pending_tasks_is_idempotent_and_does_not_claim_task(db_session):
    import uuid

    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.work_item_user import WorkItemUserModel
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    tenant, user = _seed_actor(db_session, tenant_id="tenant-reconcile")
    lane_name = "Submitters"
    lane_group_id = workflow.api.resolve_lane_assignment_id(lane_name, tenant.id)
    db_session.add(
        GroupModel(
            id=lane_group_id,
            name=lane_name,
            identifier=f"{tenant.id}:{lane_name}",
            authorization_key=f"authorization:lane:{lane_group_id}",
        )
    )
    db_session.add(
        UserGroupAssignmentModel(
            user_id=user.id,
            group_id=lane_group_id,
        )
    )
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="reconcile/process",
        process_model_display_name="Reconcile process",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.user_input_required.value,
    )
    db_session.add(instance)
    db_session.flush()
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant.id,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="reconcile/process",
        properties_json={},
    )
    db_session.add(definition)
    db_session.flush()
    instance.bpmn_process_definition_id = definition.id
    bpmn_process = BpmnProcessModel(
        m8f_tenant_id=tenant.id,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash=uuid.uuid4().hex,
    )
    db_session.add(bpmn_process)
    db_session.flush()
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    task_definition = TaskDefinitionModel(
        m8f_tenant_id=tenant.id,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier="submit",
        bpmn_name="Submit",
        typename="UserTask",
        properties_json={},
    )
    db_session.add(task_definition)
    db_session.flush()
    guid = str(uuid.uuid4())
    db_session.add(
        TaskModel(
            m8f_tenant_id=tenant.id,
            guid=guid,
            bpmn_process_id=bpmn_process.id,
            process_instance_id=instance.id,
            task_definition_id=task_definition.id,
            state="READY",
            properties_json={"lane": lane_name},
            json_data_hash=uuid.uuid4().hex,
            python_env_data_hash=uuid.uuid4().hex,
        )
    )
    db_session.flush()
    task = WorkItemModel(
        m8f_tenant_id=tenant.id,
        process_instance_id=instance.id,
        lane_assignment_id=lane_group_id,
        task_guid=guid,
        task_status="READY",
        completed=False,
        actual_owner_id=None,
    )
    db_session.add(task)
    db_session.flush()

    first = workflow.reconcile_pending_tasks_for_user(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
    )
    second = workflow.reconcile_pending_tasks_for_user(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    assert [item.id for item in first] == [task.id]
    assert second == []
    assignments = db_session.query(WorkItemUserModel).filter_by(work_item_id=task.id).all()
    assert [(item.user_id, item.added_by) for item in assignments] == [(user.id, "lane_assignment")]
    assert task.actual_owner_id is None


def test_emit_process_instance_terminal_log_records_duration(db_session, caplog):
    import uuid

    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus

    tenant, user = _seed_actor(db_session, tenant_id="tenant-metrics")
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant.id,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="Process_metrics",
        properties_json={},
    )
    db_session.add(definition)
    db_session.flush()
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="finance/approval",
        process_model_display_name="Approval",
        process_initiator_id=user.id,
        bpmn_process_definition_id=definition.id,
        status=ProcessInstanceStatus.complete.value,
        started_at=datetime.fromtimestamp(1_700_000_000, UTC),
        ended_at=datetime.fromtimestamp(1_700_000_042, UTC),
        created_at=datetime.fromtimestamp(1_700_000_000, UTC),
        updated_at=datetime.fromtimestamp(1_700_000_042, UTC),
    )
    db_session.add(instance)
    db_session.flush()
    caplog.set_level(logging.INFO, logger="m8flow_backend.workflow")

    status = workflow._emit_process_instance_terminal_log(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    assert status == "complete"
    records = [r for r in caplog.records if r.getMessage() == "process instance completed"]
    assert len(records) == 1
    assert records[0].duration_seconds == 42.0
    assert records[0].process_instance_status == "complete"
    assert records[0].process_model_identifier == "finance/approval"
    assert records[0].m8flow_tenant_id == tenant.id


@pytest.mark.parametrize("sequential", [True, False], ids=["sequential", "default-parallel"])
def test_catalog_accepts_multi_instance_task(db_session, tmp_path, monkeypatch, sequential):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    fixture = BPMN.with_name("simple-multi-instance.bpmn")
    xml = fixture.read_text(encoding="utf-8")
    if sequential:
        xml = xml.replace(
            "<bpmn:multiInstanceLoopCharacteristics>",
            '<bpmn:multiInstanceLoopCharacteristics isSequential="true">',
        )
    else:
        xml = xml.replace(' isSequential="true"', "")

    catalog.save(
        db_session,
        path="bpmn-gap-tracker-tests/simple-multi-instance",
        xml=xml,
        tenant_id=tenant.id,
        user_id=user.id,
    )

    saved_file = (
        tmp_path
        / tenant.id
        / "bpmn-gap-tracker-tests"
        / "simple-multi-instance"
        / "simple-multi-instance.bpmn"
    )
    assert saved_file.read_text(encoding="utf-8") == xml


@pytest.mark.parametrize("core_supports", [True, False], ids=["core-with-multi-instance-runtime", "core-1.0.0b3"])
def test_catalog_saves_parallel_multi_instance_completion_condition_only_on_a_supporting_core(
    db_session, tmp_path, monkeypatch, core_supports
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    monkeypatch.setattr(catalog, "_core_runs_parallel_completion_conditions", lambda: core_supports)
    tenant, user = _seed_actor(db_session)
    xml = BPMN.with_name("simple-multi-instance.bpmn").read_text(encoding="utf-8")
    xml = xml.replace(
        "<bpmn:loopDataOutputRef>par_out</bpmn:loopDataOutputRef>",
        "<bpmn:loopDataOutputRef>par_out</bpmn:loopDataOutputRef>"
        "<bpmn:completionCondition>nrOfCompletedInstances &gt;= 2</bpmn:completionCondition>",
        1,
    )

    saved = tmp_path / tenant.id / "p" / "parallel-condition" / "parallel-condition.bpmn"
    if not core_supports:
        with pytest.raises(ApiError, match="installed core does not support completion conditions on parallel"):
            catalog.save(db_session, path="p/parallel-condition", xml=xml, tenant_id=tenant.id, user_id=user.id)
        assert not saved.exists()
        return

    catalog.save(db_session, path="p/parallel-condition", xml=xml, tenant_id=tenant.id, user_id=user.id)

    assert "nrOfCompletedInstances &gt;= 2" in saved.read_text(encoding="utf-8")


def test_catalog_rejects_negative_multi_instance_cardinality(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = BPMN.with_name("simple-multi-instance.bpmn").read_text(encoding="utf-8")
    xml = xml.replace(
        "<bpmn:loopDataInputRef>items</bpmn:loopDataInputRef>",
        "<bpmn:loopCardinality>-1</bpmn:loopCardinality>",
        1,
    )
    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError) as error:
        catalog.save(db_session, path="bad/negative-cardinality", xml=xml, tenant_id=tenant.id, user_id=user.id)

    assert error.value.status_code == 400
    assert error.value.error_code == "invalid_process_model"
    assert "loopCardinality must be zero or a positive integer" in str(error.value)


@pytest.mark.parametrize(
    "output_item",
    [
        '<bpmn:outputDataItem name="o1" />',
        '<bpmn:outputDataItem id="" name="o1" />',
        "<bpmn:outputDataItem />",
        '<bpmn:outputDataItem id="o1 with space" name="o1" />',
        '<bpmn:outputDataItem id="${o1}" name="o1" />',
    ],
    ids=["missing-id", "empty-id", "missing-attributes", "space-in-id", "expression-as-id"],
)
def test_catalog_rejects_multi_instance_output_item_without_valid_id(
    db_session, tmp_path, monkeypatch, output_item
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = BPMN.with_name("simple-multi-instance.bpmn").read_text(encoding="utf-8").replace(
        '<bpmn:outputDataItem id="o1" name="o1" />',
        output_item,
        1,
    )
    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError) as error:
        catalog.save(db_session, path="bad/output-item", xml=xml, tenant_id=tenant.id, user_id=user.id)

    assert error.value.status_code == 400
    assert error.value.error_code == "invalid_process_model"
    assert "outputDataItem must include a non-empty valid BPMN id" in str(error.value)


def test_catalog_rejects_multi_instance_input_item_with_invalid_bpmn_id(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = BPMN.with_name("simple-multi-instance.bpmn").read_text(encoding="utf-8").replace(
        '<bpmn:inputDataItem id="it1" name="it1" />',
        '<bpmn:inputDataItem id="item value" name="it1" />',
        1,
    )
    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError) as error:
        catalog.save(db_session, path="bad/input-item-id", xml=xml, tenant_id=tenant.id, user_id=user.id)

    assert error.value.status_code == 400
    assert error.value.error_code == "invalid_process_model"
    assert "inputDataItem must include a non-empty valid BPMN id" in str(error.value)


@pytest.mark.parametrize("entrypoint", ["save", "file_import"], ids=["save", "file-import"])
@pytest.mark.parametrize(
    "malformed_xml",
    [
        "<bpmn:definitions>",
        "<bpmn:definitions><bpmn:process></bpmn:definitions>",
        "<bpmn:definitions><bpmn:callActivity",
    ],
    ids=["unclosed-root", "mismatched-tags", "partial-unsupported-construct"],
)
def test_catalog_malformed_bpmn_has_consistent_error(db_session, tmp_path, monkeypatch, entrypoint, malformed_xml):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    model_id = "bpmn-gap-tracker-tests/malformed"
    if entrypoint == "file_import":
        catalog.save(
            db_session,
            path=model_id,
            xml=BPMN.with_name("simple-multi-instance.bpmn").read_text(encoding="utf-8"),
            tenant_id=tenant.id,
            user_id=user.id,
        )

    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError) as error:
        if entrypoint == "save":
            catalog.save(
                db_session,
                path=model_id,
                xml=malformed_xml,
                tenant_id=tenant.id,
                user_id=user.id,
            )
        else:
            catalog.create_model_file(
                db_session,
                tenant_id=tenant.id,
                process_model_identifier=model_id,
                file_name="uploaded-malformed.bpmn",
                content=malformed_xml.encode("utf-8"),
                user_id=user.id,
            )

    assert error.value.status_code == 400
    assert error.value.error_code == "invalid_process_model"
    assert error.value.message == "BPMN XML is malformed"


def _start_invoice_instance(
    db_session, tmp_path, monkeypatch, display_name: str | None = None, *, tenant_id: str = "tenant-a"
):
    import json

    for name in (
        "record_process_instance_created",
        "record_process_instance_active_delta",
        "record_process_instance_terminal",
    ):
        monkeypatch.setattr(f"m8flow_backend.workflow.{name}", lambda *_a, **_k: None)
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session, tenant_id=tenant_id)
    catalog.save(
        db_session,
        path="invoices/approval",
        xml=BPMN.read_text(encoding="utf-8"),
        tenant_id=tenant.id,
        user_id=user.id,
    )
    if display_name is not None:
        meta = tmp_path / tenant.id / "invoices" / "approval" / "process_model.json"
        data = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        data["display_name"] = display_name
        meta.write_text(json.dumps(data), encoding="utf-8")
    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
    )
    return tenant, user, instance


def test_start_uses_process_model_display_name(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.work_item import WorkItemModel

    tenant, _user, instance = _start_invoice_instance(
        db_session, tmp_path, monkeypatch, display_name="Invoice Approval"
    )
    assert instance.process_model_display_name == "Invoice Approval"
    tasks = db_session.query(WorkItemModel).filter_by(process_instance_id=instance.id).all()
    assert tasks and {t.process_model_display_name for t in tasks} == {"Invoice Approval"}
    rows, _ = workflow.list_instances_for_designer(db_session, tenant_id=tenant.id)
    assert rows[0]["process_model_display_name"] == "Invoice Approval"


def test_timer_start_identity_has_human_readable_started_by_label():
    from m8flow_backend.identity import TIMER_SYSTEM_USERNAME

    assert workflow._started_by_display_name(TIMER_SYSTEM_USERNAME) == "M8flow scheduler"
    assert workflow._started_by_display_name("reviewer") == "reviewer"
    assert workflow._started_by_display_name(None) == ""


def test_read_repairs_instances_stored_with_model_id_as_display_name(db_session, tmp_path, monkeypatch):
    tenant, _user, instance = _start_invoice_instance(
        db_session, tmp_path, monkeypatch, display_name="Invoice Approval"
    )
    instance.process_model_display_name = "invoices/approval"  # pre-fix row
    db_session.flush()
    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )
    assert detail["process_model_display_name"] == "Invoice Approval"


def test_instance_diagram_shows_task_failed_event_as_error_even_if_engine_terminated_task(
    db_session, tmp_path, monkeypatch
):
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    tenant, user, instance = _start_invoice_instance(db_session, tmp_path, monkeypatch)
    task = (
        db_session.query(TaskModel)
        .join(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .filter(
            TaskModel.process_instance_id == instance.id,
            TaskDefinitionModel.bpmn_identifier == "approve",
        )
        .one()
    )
    # Spiff marks the throwing task TERMINATED when it unwinds after an error.
    task.state = "TERMINATED"
    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id=tenant.id,
            process_instance_id=instance.id,
            event_type="task_failed",
            occurred_at=datetime.now(UTC),
            task_guid=task.guid,
        )
    )
    db_session.flush()

    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    failed_task = next(item for item in detail["tasks"] if item["guid"] == task.guid)
    assert failed_task["state"] == "ERROR"


def test_instance_diagram_falls_back_to_the_snapshot_when_a_start_failure_saved_no_task_rows(
    db_session, monkeypatch
):
    """A failure while starting leaves core's workflow snapshot but no task
    rows, so the diagram had nothing to colour. It reads the snapshot instead."""
    from m8flow_core.models.process_instance import ProcessInstanceModel

    tenant, user = _seed_actor(db_session)
    snapshot = {
        "spec": {
            "task_specs": {
                "Start": {"typename": "BpmnStartTask", "bpmn_name": None},
                "Work": {"typename": "ServiceTask", "bpmn_name": "GET returns 404"},
                "NormalPath": {"typename": "ScriptTask", "bpmn_name": "Normal path"},
                "Sub": {"typename": "SubWorkflowTask", "bpmn_name": "Sub-process"},
            }
        },
        "tasks": {
            "g-start": {"task_spec": "Start", "state": 64, "last_state_change": 1.0},
            "g-work": {"task_spec": "Work", "state": 128, "last_state_change": 2.0},
            "g-normal": {"task_spec": "NormalPath", "state": 4, "last_state_change": 1.5},
        },
        "subprocess_specs": {
            "Sub": {"task_specs": {"Inner": {"typename": "ScriptTask", "bpmn_name": "Inner"}}}
        },
        "subprocesses": {
            "g-sub": {
                "spec": "Sub",
                "tasks": {"g-inner": {"task_spec": "Inner", "state": 256, "last_state_change": 3.0}},
            }
        },
    }
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/fails-at-start",
        process_model_display_name="Fails at start",
        process_initiator_id=user.id,
        status="error",
    )
    db_session.add(instance)
    db_session.flush()
    # Core reads the snapshot from the instance's process JSON data.
    monkeypatch.setattr(
        ProcessInstanceModel, "workflow_state_json", property(lambda _self: json.dumps(snapshot))
    )

    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    by_guid = {task["guid"]: task for task in detail["tasks"]}
    assert by_guid["g-work"]["bpmn_identifier"] == "Work"
    assert by_guid["g-work"]["state"] == "ERROR"
    assert by_guid["g-work"]["typename"] == "ServiceTask"
    assert by_guid["g-work"]["bpmn_name"] == "GET returns 404"
    assert by_guid["g-work"]["last_state_change"] == 2.0
    assert by_guid["g-start"]["state"] == "COMPLETED"
    assert by_guid["g-normal"]["state"] == "FUTURE"
    # Core keys a sub-process's tasks as "<spec>::<task>", as in its task rows.
    assert by_guid["g-inner"]["bpmn_identifier"] == "Sub::Inner"
    assert by_guid["g-inner"]["state"] == "CANCELLED"

    # Clicking the failed task on the diagram opens it from the snapshot too.
    clicked = workflow.get_instance_task_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid="g-work"
    )
    assert clicked["bpmn_identifier"] == "Work"
    assert clicked["state"] == "ERROR"
    assert (
        workflow.get_instance_task_for_designer(
            db_session, tenant_id="other-tenant", process_instance_id=instance.id, task_guid="g-work"
        )
        is None
    )


@pytest.mark.parametrize(
    "snapshot",
    [
        "{",  # invalid JSON
        "[]",  # not an object
        json.dumps({"tasks": [], "spec": "x", "subprocesses": {"g": "x"}}),  # wrong shapes
        json.dumps({"tasks": {"g-1": "not a task"}}),
        None,  # no snapshot
    ],
)
def test_instance_diagram_ignores_an_unreadable_snapshot(db_session, monkeypatch, snapshot):
    """A corrupt snapshot must not break the designer: no tasks, not a 500."""
    from m8flow_core.models.process_instance import ProcessInstanceModel

    tenant, user = _seed_actor(db_session)
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="examples/fails-at-start",
        process_model_display_name="Fails at start",
        process_initiator_id=user.id,
        status="error",
    )
    db_session.add(instance)
    db_session.flush()
    monkeypatch.setattr(ProcessInstanceModel, "workflow_state_json", property(lambda _self: snapshot))

    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )

    assert detail["tasks"] == []
    assert (
        workflow.get_instance_task_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid="g-1"
        )
        is None
    )


def test_delete_instance_requires_finished_status_then_removes_run_data(db_session, tmp_path, monkeypatch):
    import pytest
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.task import TaskModel

    from m8flow_backend.errors import ApiError

    tenant, user, instance = _start_invoice_instance(db_session, tmp_path, monkeypatch)
    instance_id = instance.id

    with pytest.raises(ApiError) as active:
        workflow.delete_instance(db_session, tenant_id=tenant.id, process_instance_id=instance_id)
    assert active.value.status_code == 409

    with pytest.raises(ApiError) as other_tenant:
        workflow.delete_instance(db_session, tenant_id="tenant-b", process_instance_id=instance_id)
    assert other_tenant.value.status_code == 404

    workflow.terminate_instance(
        db_session, tenant_id=tenant.id, process_instance_id=instance_id, user_id=user.id
    )
    workflow.delete_instance(db_session, tenant_id=tenant.id, process_instance_id=instance_id)
    db_session.expire_all()
    assert db_session.get(ProcessInstanceModel, instance_id) is None
    assert db_session.query(TaskModel).filter_by(process_instance_id=instance_id).count() == 0
    assert db_session.query(WorkItemModel).filter_by(process_instance_id=instance_id).count() == 0


@pytest.mark.parametrize("cyclic", [False, True], ids=["child-before-parent", "cycle"])
def test_delete_instance_uses_database_journal_foreign_keys(db_session, tmp_path, monkeypatch, cyclic):
    import sqlalchemy as sa
    from m8flow_core.models.process_instance import ProcessInstanceModel

    connection = db_session.connection()
    connection.exec_driver_sql("PRAGMA foreign_keys = ON")
    assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1

    # Core 1.1 includes the journal tables in Base.metadata, so the test fixture
    # already created them. Replace those empty tables with the deliberately
    # cyclic/non-cyclic schema this deletion-order test exercises.
    for table_name in ("compensation_record", "compensation_run", "compensation_scope"):
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS "{table_name}"')

    # Keep the journal tables outside the core metadata, like a migration-only schema.
    metadata = sa.MetaData()
    sa.Table("process_instance", metadata, sa.Column("id", sa.Integer, primary_key=True))
    columns = {
        "compensation_record": [sa.Column("scope_id", sa.ForeignKey("compensation_scope.id"))] if cyclic else [],
        "compensation_run": [],
        "compensation_scope": [sa.Column("record_id", sa.ForeignKey("compensation_record.id"), nullable=False)],
    }
    journals = {}
    for name, extra_columns in columns.items():
        journals[name] = sa.Table(
            name,
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("m8f_tenant_id", sa.String, nullable=False),
            sa.Column("process_instance_id", sa.ForeignKey("process_instance.id"), nullable=False),
            *extra_columns,
        )
    # New core releases also create these tables through ORM metadata. Replace
    # those empty tables with the migration-only FK layouts this test exercises.
    for name in ("compensation_record", "compensation_run", "compensation_scope"):
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {name}")
    for journal in journals.values():
        journal.create(connection)

    tenant, user, instance = _start_invoice_instance(db_session, tmp_path, monkeypatch)
    instance_id = instance.id
    workflow.terminate_instance(db_session, tenant_id=tenant.id, process_instance_id=instance_id, user_id=user.id)

    other_tenant, _, other_instance = _start_invoice_instance(db_session, tmp_path, monkeypatch, tenant_id="tenant-b")
    target_row = (tenant.id, instance_id)
    preserved_row = (other_tenant.id, other_instance.id)
    for tenant_id, process_instance_id in (target_row, preserved_row):
        row = dict(id=process_instance_id, m8f_tenant_id=tenant_id, process_instance_id=process_instance_id)
        db_session.execute(journals["compensation_record"].insert().values(**row))
        db_session.execute(journals["compensation_run"].insert().values(**row))
        db_session.execute(journals["compensation_scope"].insert().values(**row, record_id=process_instance_id))
        if cyclic:
            record = journals["compensation_record"]
            db_session.execute(
                record.update().where(record.c.id == process_instance_id).values(scope_id=process_instance_id)
            )

    if cyclic:
        with pytest.raises(RuntimeError, match="cyclic compensation journal foreign keys"):
            workflow.delete_instance(db_session, tenant_id=tenant.id, process_instance_id=instance_id)
        assert db_session.get(ProcessInstanceModel, instance_id) is not None
        expected_rows = {target_row, preserved_row}
    else:
        assert workflow.delete_instance(db_session, tenant_id=tenant.id, process_instance_id=instance_id) == instance_id
        assert db_session.get(ProcessInstanceModel, instance_id) is None
        expected_rows = {preserved_row}

    assert db_session.get(ProcessInstanceModel, other_instance.id) is not None
    for journal in journals.values():
        assert set(db_session.execute(sa.select(journal.c.m8f_tenant_id, journal.c.process_instance_id))) == expected_rows


def _seed_submitter(session, tenant):
    """A start-only actor: V1 `user` role, no `process_definition.import` grant."""
    from m8flow_core.services.authorization import ensure_v1_role

    user = identity.ensure_user(
        session,
        username="submitter",
        service="https://example.test/realms/m8flow",
        service_id="submitter-1",
        email="submitter@example.test",
    )
    identity.ensure_membership(session, user, tenant)
    identity.sync_groups(
        session,
        user=user,
        group_identifiers=[f"{tenant.id}:submitter"],
        tenant_id=tenant.id,
    )
    ensure_v1_role(session, tenant_id=tenant.id, role_name="user", user_ids=(user.id,))
    session.flush()
    return user


def _write_unimported_model(tenant_id: str, path: str = "invoices/approval") -> None:
    """The missing-definition state: the model is on disk (bind mount survives a clean build)
    but its definition is gone from the wiped database."""
    catalog.write_spec_file(
        tenant_id=tenant_id,
        path=path,
        file_name=f"{path.rsplit('/', 1)[-1]}.bpmn",
        content=BPMN.read_bytes(),
    )


def _imported_versions(session, tenant_id: str, path: str = "invoices/approval") -> int:
    from m8flow_core.models.process_model_bpmn_version import ProcessModelBpmnVersionModel

    return (
        session.query(ProcessModelBpmnVersionModel)
        .filter_by(m8f_tenant_id=tenant_id, process_model_identifier=path)
        .count()
    )


def test_start_reimports_model_missing_from_db(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _write_unimported_model(tenant.id)
    assert _imported_versions(db_session, tenant.id) == 0

    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
    )

    assert instance.id
    assert _imported_versions(db_session, tenant.id) == 1


def test_submitter_can_start_model_missing_from_db(db_session, tmp_path, monkeypatch):
    """Re-import must not need the caller's own import grant, or a submitter (and the
    NATS service user) trades the 404 for a 403."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, _editor = _seed_actor(db_session)
    submitter = _seed_submitter(db_session, tenant)
    _write_unimported_model(tenant.id)

    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=submitter.id, process_model_identifier="invoices/approval"
    )

    assert instance.process_initiator_id == submitter.id


def test_start_without_bpmn_on_disk_is_still_404(db_session, tmp_path, monkeypatch):
    import pytest
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)

    with pytest.raises(ApiError) as excinfo:
        workflow.start(
            db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/missing"
        )
    assert excinfo.value.status_code == 404


def test_read_primary_bpmn_does_not_escape_the_tenant_root(tmp_path, monkeypatch):
    """The re-import runs under a scoped import grant, so a `..` model id must not
    pull another tenant's BPMN into this tenant."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    _write_unimported_model("tenant-b")

    assert catalog.read_primary_bpmn(tenant_id="tenant-b", process_model_identifier="invoices/approval")
    assert (
        catalog.read_primary_bpmn(tenant_id="tenant-a", process_model_identifier="../tenant-b/invoices/approval")
        is None
    )


def test_read_primary_bpmn_needs_a_model_below_the_tenant_root(tmp_path, monkeypatch):
    """Ids resolving to the root itself are not a model, so a stray BPMN there is not
    read. (Why the guard is `root in parents`, not `is_relative_to(root)`.)"""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    _write_unimported_model("tenant-a")
    (tmp_path / "tenant-a" / "stray.bpmn").write_bytes(BPMN.read_bytes())

    for model_id in ("", ".", "invoices/..", "invoices/approval/../.."):
        assert catalog.read_primary_bpmn(tenant_id="tenant-a", process_model_identifier=model_id) is None, model_id


def test_read_primary_bpmn_of_a_file_deleted_after_the_checks_is_none(tmp_path, monkeypatch):
    """A model deleted mid-Start maps to the same 404 as one never there, not a 500."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    _write_unimported_model("tenant-a")
    real_is_file = Path.is_file

    def is_file_then_delete(self, *args, **kwargs):
        found = real_is_file(self, *args, **kwargs)
        if found and self.suffix == ".bpmn":
            self.unlink()
        return found

    monkeypatch.setattr(Path, "is_file", is_file_then_delete)

    assert catalog.read_primary_bpmn(tenant_id="tenant-a", process_model_identifier="invoices/approval") is None


def test_read_primary_bpmn_does_not_follow_a_symlink_out_of_the_tenant_root(tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    _write_unimported_model("tenant-b")
    model_dir = tmp_path / "tenant-a" / "invoices" / "approval"
    model_dir.mkdir(parents=True)
    try:
        (model_dir / "approval.bpmn").symlink_to(
            tmp_path / "tenant-b" / "invoices" / "approval" / "approval.bpmn"
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is unavailable")
        raise

    assert catalog.read_primary_bpmn(tenant_id="tenant-a", process_model_identifier="invoices/approval") is None


def test_start_of_a_non_utf8_bpmn_on_disk_is_a_400_not_a_500(db_session, tmp_path, monkeypatch):
    import pytest
    from m8flow_backend.errors import ApiError

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.write_spec_file(
        tenant_id=tenant.id, path="invoices/approval", file_name="approval.bpmn", content=b"\xff\xfe<bpmn/>"
    )

    with pytest.raises(ApiError) as excinfo:
        workflow.start(
            db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
        )
    assert (excinfo.value.status_code, excinfo.value.error_code) == (400, "invalid_file_content")


def test_start_runs_the_bpmn_on_disk_not_an_older_imported_version(db_session, tmp_path, monkeypatch):
    """The catalog lists and guards the file on disk, so Start must run that file too --
    not whichever version the database imported last (e.g. after a spec-dir restore)."""
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = BPMN.read_text(encoding="utf-8")
    catalog.save(db_session, path="invoices/approval", xml=xml, tenant_id=tenant.id, user_id=user.id)
    on_disk = xml.replace("</bpmn:definitions>", "<!-- edited outside the app --></bpmn:definitions>")
    catalog.write_spec_file(
        tenant_id=tenant.id, path="invoices/approval", file_name="approval.bpmn", content=on_disk.encode()
    )

    instance = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
    )

    definition = db_session.get(BpmnProcessDefinitionModel, instance.bpmn_process_definition_id)
    assert definition.source_bpmn_xml == on_disk


def test_start_attributes_the_instance_to_the_started_copy(db_session, tmp_path, monkeypatch):
    """Identical XML shares one definition row, which names the model imported last.
    Starting the original must not create (and authorize) the instance as the copy.

    The saves are committed, as they are in real (earlier) requests: core then
    prepares the instance in an independent session that can see the shared
    definition, which used to wait forever on Start's uncommitted import.
    """
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    xml = BPMN.read_text(encoding="utf-8")
    for path in ("invoices/approval", "invoices/approval-copy"):
        catalog.save(db_session, path=path, xml=xml, tenant_id=tenant.id, user_id=user.id)
    db_session.commit()
    imports: list[str] = []
    real_import = workflow.import_definition
    monkeypatch.setattr(
        workflow,
        "import_definition",
        lambda session, **kwargs: imports.append(kwargs["bpmn_identifier"]) or real_import(session, **kwargs),
    )

    first = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
    )
    db_session.commit()  # request boundary
    again = workflow.start(
        db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval"
    )

    assert first.process_model_identifier == again.process_model_identifier == "invoices/approval"
    # Re-pointed once; the second Start finds it already pointing here.
    assert imports == ["invoices/approval"]


def test_starting_an_unchanged_model_does_not_reimport_it(db_session, tmp_path, monkeypatch):
    """Import re-syncs timer-start jobs (recomputing run_at), so a plain Start of an
    already-imported model must not import again -- nor commit the caller's session,
    which only the import path does."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(
        db_session, path="invoices/approval", xml=BPMN.read_text(encoding="utf-8"), tenant_id=tenant.id, user_id=user.id
    )
    imports: list[str] = []
    real_import = workflow.import_definition
    monkeypatch.setattr(
        workflow,
        "import_definition",
        lambda session, **kwargs: imports.append(kwargs["bpmn_identifier"]) or real_import(session, **kwargs),
    )

    commits: list[int] = []
    real_commit = db_session.commit
    monkeypatch.setattr(db_session, "commit", lambda: commits.append(1) or real_commit())

    workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval")

    assert imports == []
    assert commits == []


def test_start_that_imports_commits_what_the_caller_staged(db_session, tmp_path, monkeypatch):
    """Codifies `start()`'s documented contract: the import path commits the caller's
    session, so a write staged before Start survives a later rollback, as does the import."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _write_unimported_model(tenant.id)
    user.email = "staged@example.test"

    workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="invoices/approval")
    db_session.rollback()

    assert user.email == "staged@example.test"
    assert _imported_versions(db_session, tenant.id) == 1


def test_start_import_policy_grants_the_import_and_nothing_else(db_session):
    from m8flow_core import api
    from m8flow_core.services.authorization import build_authorization_request

    tenant, _editor = _seed_actor(db_session)
    submitter = _seed_submitter(db_session, tenant)

    def allowed(command_key: str) -> bool:
        request = build_authorization_request(
            tenant_id=tenant.id, actor_user_id=submitter.id, command_key=command_key
        )
        return workflow._StartImportPolicy().authorize(db_session, request).allowed

    assert allowed(api.PROCESS_DEFINITION_IMPORT_COMMAND)
    assert not allowed(api.PROCESS_TERMINATE_COMMAND)


_TWO_STEP_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="http://x">
  <bpmn:process id="two_step" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:userTask id="step1" />
    <bpmn:scriptTask id="script1"><bpmn:script>computed = 7</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="step2" />
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="step1" />
    <bpmn:sequenceFlow id="f2" sourceRef="step1" targetRef="script1" />
    <bpmn:sequenceFlow id="f3" sourceRef="script1" targetRef="step2" />
    <bpmn:sequenceFlow id="f4" sourceRef="step2" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_finished_tasks_show_their_own_data_not_later_steps(db_session, tmp_path, monkeypatch):
    """Like SpiffArena's per-task json_data: each finished task shows what was in
    scope plus what it set -- never what later steps collected. Core's task rows
    keep {}, so the data is rebuilt from the deltas in the saved workflow state."""
    from sqlalchemy import select

    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="p/two", xml=_TWO_STEP_BPMN, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="p/two")
    for payload in ({"amount": 42}, {"ssn": "123-45-6789"}):
        task = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)[0]
        workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
        workflow.complete(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id, task_payload=payload)

    guids = dict(
        db_session.execute(
            select(TaskDefinitionModel.bpmn_identifier, TaskModel.guid)
            .join(TaskModel, TaskModel.task_definition_id == TaskDefinitionModel.id)
            .where(TaskModel.process_instance_id == instance.id)
        ).all()
    )

    def data_of(bpmn_identifier):
        return workflow.get_instance_task_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid=guids[bpmn_identifier]
        )["data"]

    assert data_of("start") == {}
    assert data_of("step1") == {"amount": 42}
    assert data_of("script1") == {"amount": 42, "computed": 7}
    assert data_of("step2") == {"amount": 42, "computed": 7, "ssn": "123-45-6789"}


def test_task_data_replay_applies_deletions_and_starts_subprocesses_at_their_root():
    from types import SimpleNamespace

    state = {
        "tasks": {
            "root": {"parent": None, "data": {"a": 1}, "delta": {}},
            "t1": {"parent": "root", "data": {}, "delta": {"updates": {"b": 2}, "deletions": ["a"]}},
        },
        "subprocesses": {
            "t1": {
                "tasks": {
                    # Parent lives in the outer workflow, so this root holds full data.
                    "sub_root": {"parent": "t1", "data": {"b": 2, "c": 3}, "delta": {}},
                    "s1": {"parent": "sub_root", "data": {}, "delta": {"updates": {"c": 4}, "deletions": []}},
                }
            }
        },
    }
    instance = SimpleNamespace(workflow_state_json=json.dumps(state))

    assert workflow._task_data_from_workflow_state(instance, "t1") == {"b": 2}
    assert workflow._task_data_from_workflow_state(instance, "s1") == {"b": 2, "c": 4}
    assert workflow._task_data_from_workflow_state(instance, "missing") == {}


def test_terminate_instance_cancels_its_open_external_form_links(db_session, tmp_path, monkeypatch):
    """after a terminate the emailed link still reported actionable=true."""
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel

    tenant, user, instance = _start_invoice_instance(db_session, tmp_path, monkeypatch)
    row = ExternalFormRequestModel(
        m8f_tenant_id=tenant.id,
        reference_id="ref-terminate",
        process_instance_id=instance.id,
        task_guid="any-task",
        recipient_user_id=user.id,
        email="r@example.test",
        external_form_url="https://forms.example/f",
        status="notified",
        attempts=1,
    )
    db_session.add(row)
    db_session.flush()

    workflow.terminate_instance(db_session, tenant_id=tenant.id, process_instance_id=instance.id, user_id=user.id)

    db_session.expire_all()
    assert db_session.get(ExternalFormRequestModel, row.id).status == "cancelled"


_DATA_OBJECT_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="http://x">
  <bpmn:process id="data_object_flow" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:userTask id="fill" />
    <bpmn:scriptTask id="prepare">
      <bpmn:dataOutputAssociation id="out"><bpmn:targetRef>ref_request</bpmn:targetRef></bpmn:dataOutputAssociation>
      <bpmn:script>obj_request = {"title": title}</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:userTask id="after" />
    <bpmn:endEvent id="end" />
    <bpmn:dataObject id="obj_request" />
    <bpmn:dataObjectReference id="ref_request" dataObjectRef="obj_request" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fill" />
    <bpmn:sequenceFlow id="f2" sourceRef="fill" targetRef="prepare" />
    <bpmn:sequenceFlow id="f3" sourceRef="prepare" targetRef="after" />
    <bpmn:sequenceFlow id="f4" sourceRef="after" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def _start_first_task(db_session, tmp_path, monkeypatch, xml):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="p/task_data_round_trip", xml=xml, tenant_id=tenant.id, user_id=user.id)
    instance = workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="p/task_data_round_trip")
    (task,) = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    return tenant, user, instance, task


def test_task_form_values_do_not_expose_the_engine_data_object_store(db_session, tmp_path, monkeypatch):
    """the designer posts every form value back on submit, so engine
    state in the values ends up in the completion payload."""
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend import human_task

    tenant, _user, _instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _DATA_OBJECT_BPMN)

    form = human_task.form_schema_for_task(
        db_session, tenant_id=tenant.id, work_item=db_session.get(WorkItemModel, task.id)
    )

    assert "data_objects" not in form["values"]


def test_submitted_data_objects_key_cannot_replace_the_engine_store(db_session, tmp_path, monkeypatch):
    """a posted ``data_objects`` reached core as a string, replaced
    Spiff's data-object store and crashed the next data-output step with
    TypeError -- a generic 500 with nothing saved."""
    from m8flow_core.models.json_data import JsonDataModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel

    tenant, user, instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _DATA_OBJECT_BPMN)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)

    workflow.complete(
        db_session,
        tenant_id=tenant.id,
        work_item_id=task.id,
        user_id=user.id,
        task_payload={"title": "sample", "data_objects": {"obj_request": None}},
    )

    pending = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    assert [t.task_name for t in pending] == ["after"]
    db_session.expire_all()
    stored = db_session.get(ProcessInstanceModel, instance.id)
    workflow_data = JsonDataModel.get_for_tenant(db_session, tenant.id, stored.bpmn_process.json_data_hash).data
    assert workflow_data["data_objects"] == {"obj_request": {"title": "sample"}}
    keys = {
        row.key
        for row in db_session.query(ProcessInstanceMetadataModel).filter_by(process_instance_id=instance.id)
    }
    assert "data_objects" not in keys


def test_core_bookkeeping_keys_are_never_shown_as_task_data(db_session, tmp_path, monkeypatch):
    """Core marks the submitted values a task has received under ``__m8f`` keys in its data."""
    from sqlalchemy import select

    from m8flow_core.models.task import TaskModel

    tenant, user, instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _DATA_OBJECT_BPMN)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
    workflow.complete(
        db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id, task_payload={"title": "sample"}
    )
    db_session.expire_all()

    shown = [
        workflow.get_instance_task_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid=guid
        )["data"]
        for guid in db_session.scalars(select(TaskModel.guid).where(TaskModel.process_instance_id == instance.id))
    ]
    assert any(data.get("title") == "sample" for data in shown)
    assert not [key for data in shown for key in data if key.startswith("__m8f")]


def test_a_form_cannot_set_core_bookkeeping_keys(db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel

    tenant, user, instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _DATA_OBJECT_BPMN)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
    workflow.complete(
        db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id,
        task_payload={"title": "sample", "__m8f_applied:title": "x"},
    )

    stored = db_session.query(ProcessInstanceMetadataModel).filter_by(process_instance_id=instance.id)
    assert {row.key for row in stored} == {"title"}


_NESTED_VALUE_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="http://x">
  <bpmn:process id="nested_value" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:userTask id="step1" />
    <bpmn:scriptTask id="read_nested"><bpmn:script>approved = review["ok"]</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="step2" />
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="step1" />
    <bpmn:sequenceFlow id="f2" sourceRef="step1" targetRef="read_nested" />
    <bpmn:sequenceFlow id="f3" sourceRef="read_nested" targetRef="step2" />
    <bpmn:sequenceFlow id="f4" sourceRef="step2" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_nested_payload_values_reach_the_workflow_as_objects(db_session, tmp_path, monkeypatch):
    """Core decodes stored payload values with ast.literal_eval, so JSON
    true/false/null made a nested value arrive as a string (for example a
    variableName form with a checkbox)."""
    from sqlalchemy import select

    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    tenant, user, instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _NESTED_VALUE_BPMN)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)

    workflow.complete(
        db_session,
        tenant_id=tenant.id,
        work_item_id=task.id,
        user_id=user.id,
        task_payload={"review": {"ok": True, "note": None}},
    )

    guids = dict(
        db_session.execute(
            select(TaskDefinitionModel.bpmn_identifier, TaskModel.guid)
            .join(TaskModel, TaskModel.task_definition_id == TaskDefinitionModel.id)
            .where(TaskModel.process_instance_id == instance.id)
        ).all()
    )
    data = workflow.get_instance_task_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid=guids["step2"]
    )["data"]
    assert data["review"] == {"ok": True, "note": None}
    assert data["approved"] is True


_FAILING_SCRIPT_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="http://x">
  <bpmn:process id="failing_script" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:userTask id="fill" />
    <bpmn:scriptTask id="fail" name="Deliberate failure"><bpmn:script>raise Exception("deliberate")</bpmn:script></bpmn:scriptTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fill" />
    <bpmn:sequenceFlow id="f2" sourceRef="fill" targetRef="fail" />
    <bpmn:sequenceFlow id="f3" sourceRef="fail" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_script_failure_after_submit_is_shown_on_the_failed_step(db_session, tmp_path, monkeypatch):
    """a real SpiffWorkflow task id is a UUID, not a str, so the
    script-failure branch never matched and the user got the generic 500 with
    nothing recorded: no Error status, no red step, no Events entry."""
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend.errors import ApiError

    tenant, user, instance, task = _start_first_task(db_session, tmp_path, monkeypatch, _FAILING_SCRIPT_BPMN)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)

    with pytest.raises(ApiError) as failed:
        workflow.complete(
            db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id, task_payload={"a": "1"}
        )

    assert failed.value.error_code == "automatic_step_failed"
    assert "Deliberate failure" in failed.value.message
    db_session.expire_all()
    assert db_session.get(WorkItemModel, task.id).completed is True
    assert db_session.get(ProcessInstanceModel, instance.id).status == "error"
    detail = workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )
    assert {t["bpmn_identifier"]: t["state"] for t in detail["tasks"]}["fail"] == "ERROR"
    events = workflow.list_instance_events_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )["results"]
    (failed_event,) = [e for e in events if e["event_type"] == "task_failed"]
    assert failed_event["task_identifier"] == "fail"
    assert "deliberate" in failed_event["error_message"]


def test_designer_list_active_and_completed_today_filters_match_home_counts(db_session):
    """Home stat cards link to these list filters, so they must return
    exactly the instances the cards count."""
    from datetime import timedelta

    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus

    tenant, user = _seed_actor(db_session)
    now = datetime.now(UTC)
    seeded = {
        "running": (ProcessInstanceStatus.running, None),
        "waiting": (ProcessInstanceStatus.waiting, None),
        "suspended": (ProcessInstanceStatus.suspended, None),
        "error": (ProcessInstanceStatus.error, None),
        "done_today": (ProcessInstanceStatus.complete, now),
        "done_before": (ProcessInstanceStatus.complete, now - timedelta(days=2)),
    }
    ids = {}
    for name, (status, ended_at) in seeded.items():
        instance = ProcessInstanceModel(
            m8f_tenant_id=tenant.id,
            process_model_identifier=f"home_filters/{name}",
            process_model_display_name=name,
            process_initiator_id=user.id,
            status=status.value,
            ended_at=ended_at,
        )
        db_session.add(instance)
        db_session.flush()
        ids[name] = instance.id

    active, page = workflow.list_instances_for_designer(db_session, tenant_id=tenant.id, status="active")
    assert {row["id"] for row in active} == {ids["running"], ids["waiting"]}
    assert page["total"] == workflow.count_active_process_instances(db_session, tenant_id=tenant.id)

    today, page = workflow.list_instances_for_designer(
        db_session, tenant_id=tenant.id, status="complete", completed_today=True
    )
    assert [row["id"] for row in today] == [ids["done_today"]]
    assert page["total"] == workflow.count_process_instances_completed_today(db_session, tenant_id=tenant.id)

    errors, _ = workflow.list_instances_for_designer(db_session, tenant_id=tenant.id, status="error")
    assert [row["id"] for row in errors] == [ids["error"]]


_MI_REVIEW_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"
  id="Defs_mi_review" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="Process_mi_review" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="prep"><bpmn:script>items = ['a', 'b', 'c']</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="review">
      <bpmn:extensionElements>
        <spiffworkflow:instructionsForEndUser>Review {{ it }}</spiffworkflow:instructionsForEndUser>
      </bpmn:extensionElements>
      <bpmn:multiInstanceLoopCharacteristics>
        <bpmn:loopDataInputRef>items</bpmn:loopDataInputRef>
        <bpmn:loopDataOutputRef>out</bpmn:loopDataOutputRef>
        <bpmn:inputDataItem id="it" name="it" />
        <bpmn:outputDataItem id="res" name="res" />
      </bpmn:multiInstanceLoopCharacteristics>
    </bpmn:userTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="prep" />
    <bpmn:sequenceFlow id="f2" sourceRef="prep" targetRef="review" />
    <bpmn:sequenceFlow id="f3" sourceRef="review" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_multi_instance_review_forms_show_their_own_item(db_session, tmp_path, monkeypatch):
    """an iteration's input item and counters exist only on its task,
    so its form values and instructions must come from the task's own scope."""
    pytest.importorskip(
        "m8flow_core.services.multi_instance_runtime", reason="needs the m8flow-core release with multi-instance runtime support"
    )
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend import human_task

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="p/multi_instance", xml=_MI_REVIEW_BPMN, tenant_id=tenant.id, user_id=user.id)
    workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="p/multi_instance")
    reviews = sorted(
        workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id), key=lambda task: task.id
    )

    def values(task):
        work_item = db_session.get(WorkItemModel, task.id)
        return human_task.form_schema_for_task(db_session, tenant_id=tenant.id, work_item=work_item)["values"]

    assert [(values(task)["it"], values(task)["loopCounter"]) for task in reviews] == [("a", 0), ("b", 1), ("c", 2)]
    second = db_session.get(WorkItemModel, reviews[1].id)
    assert human_task.instructions_for_task(db_session, tenant_id=tenant.id, work_item=second) == "Review b"

    # The designer posts every prefilled value back; that must not leak into
    # the other reviews.
    first = values(reviews[0])
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=reviews[0].id, user_id=user.id)
    workflow.complete(
        db_session,
        tenant_id=tenant.id,
        work_item_id=reviews[0].id,
        user_id=user.id,
        task_payload={**first, "res": "A"},
    )

    assert [values(task)["it"] for task in reviews[1:]] == ["b", "c"]
    assert values(reviews[1])["nrOfCompletedInstances"] == 1


_REWORK_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  id="Defs_rework" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="Process_rework" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="prep"><bpmn:script>rounds = 0</bpmn:script></bpmn:scriptTask>
    <bpmn:scriptTask id="bump"><bpmn:script>rounds = rounds + 1</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="ask" />
    <bpmn:exclusiveGateway id="again" default="f_done" />
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="prep" />
    <bpmn:sequenceFlow id="f2" sourceRef="prep" targetRef="bump" />
    <bpmn:sequenceFlow id="f3" sourceRef="bump" targetRef="ask" />
    <bpmn:sequenceFlow id="f4" sourceRef="ask" targetRef="again" />
    <bpmn:sequenceFlow id="f_redo" sourceRef="again" targetRef="bump">
      <bpmn:conditionExpression>outcome == 'redo'</bpmn:conditionExpression>
    </bpmn:sequenceFlow>
    <bpmn:sequenceFlow id="f_done" sourceRef="again" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_form_values_follow_a_script_change_after_an_earlier_submission(db_session, tmp_path, monkeypatch):
    """the first form posts ``rounds`` back as process metadata; when a
    script raises it later, the next form must show the new value."""
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend import human_task

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    catalog.save(db_session, path="p/rework", xml=_REWORK_BPMN, tenant_id=tenant.id, user_id=user.id)
    workflow.start(db_session, tenant_id=tenant.id, user_id=user.id, process_model_identifier="p/rework")

    def ask_values():
        (task,) = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
        work_item = db_session.get(WorkItemModel, task.id)
        return task, human_task.form_schema_for_task(db_session, tenant_id=tenant.id, work_item=work_item)["values"]

    task, values = ask_values()
    assert values["rounds"] == 1
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
    workflow.complete(
        db_session,
        tenant_id=tenant.id,
        work_item_id=task.id,
        user_id=user.id,
        task_payload={**values, "outcome": "redo"},
    )

    _task, values = ask_values()
    assert values["rounds"] == 2


def test_cancel_instance_cancels_open_external_form_links(db_session, tmp_path, monkeypatch):
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel

    tenant, user, instance = _start_invoice_instance(db_session, tmp_path, monkeypatch)
    row = ExternalFormRequestModel(
        m8f_tenant_id=tenant.id,
        reference_id="ref-cancel",
        process_instance_id=instance.id,
        task_guid="any-task",
        recipient_user_id=user.id,
        email="r@example.test",
        external_form_url="https://forms.example/f",
        status="notified",
        attempts=1,
    )
    db_session.add(row)
    db_session.flush()

    cancelled = workflow.cancel_instance(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id, user_id=user.id, reason="withdrawn"
    )

    assert cancelled.status == "cancelled"
    db_session.expire_all()
    assert db_session.get(ExternalFormRequestModel, row.id).status == "cancelled"
    assert workflow.latest_cancel_reason(db_session, tenant_id=tenant.id, process_instance_id=instance.id) == "withdrawn"


_HUMAN_REFUND_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="http://x">
  <bpmn:process id="human_refund" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:scriptTask id="charge"><bpmn:script>paid = True</bpmn:script></bpmn:scriptTask>
    <bpmn:boundaryEvent id="charge_undo" attachedToRef="charge" cancelActivity="false"><bpmn:compensateEventDefinition /></bpmn:boundaryEvent>
    <bpmn:userTask id="refund" isForCompensation="true"><bpmn:extensionElements>
      <spiffworkflow:postScript>assert refund_ref == "R-1"</spiffworkflow:postScript>
    </bpmn:extensionElements></bpmn:userTask>
    <bpmn:association id="undo_link" associationDirection="One" sourceRef="charge_undo" targetRef="refund" />
    <bpmn:userTask id="review" />
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="charge" />
    <bpmn:sequenceFlow id="f2" sourceRef="charge" targetRef="review" />
    <bpmn:sequenceFlow id="f3" sourceRef="review" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def test_repeated_cancel_keeps_the_undo_tasks_link_and_reports_the_end_once(db_session, tmp_path, monkeypatch):
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel

    ended = []
    monkeypatch.setattr(workflow, "record_process_instance_terminal", lambda _tenant, *, outcome: ended.append(outcome))
    tenant, user, instance, _ = _start_first_task(db_session, tmp_path, monkeypatch, _HUMAN_REFUND_BPMN)
    actor = {"tenant_id": tenant.id, "user_id": user.id}
    assert workflow.cancel_instance(db_session, **actor, process_instance_id=instance.id).status == "cancelling"
    (undo,) = workflow.list_pending_tasks(db_session, **actor)
    link = ExternalFormRequestModel(
        m8f_tenant_id=tenant.id, reference_id="ref-undo", process_instance_id=instance.id, task_guid=undo.task_guid,
        recipient_user_id=user.id, email="r@example.test", external_form_url="https://forms.example/f",
        status="notified", attempts=1,
    )
    db_session.add(link)
    db_session.commit()

    assert workflow.cancel_instance(db_session, **actor, process_instance_id=instance.id).status == "cancelling"
    db_session.expire_all()
    assert db_session.get(ExternalFormRequestModel, link.id).status == "notified"

    workflow.claim(db_session, **actor, work_item_id=undo.id)
    workflow.complete(db_session, **actor, work_item_id=undo.id, task_payload={"refund_ref": "R-1"})
    assert workflow.cancel_instance(db_session, **actor, process_instance_id=instance.id).status == "cancelled"
    assert ended == ["cancelled"]


def test_failed_script_of_a_human_undo_task_can_be_retried(db_session, tmp_path, monkeypatch):
    tenant, user, instance, _ = _start_first_task(db_session, tmp_path, monkeypatch, _HUMAN_REFUND_BPMN)
    actor = {"tenant_id": tenant.id, "user_id": user.id}
    workflow.cancel_instance(db_session, **actor, process_instance_id=instance.id)

    def submit(reference):
        (undo,) = workflow.list_pending_tasks(db_session, **actor)
        workflow.claim(db_session, **actor, work_item_id=undo.id)
        return workflow.complete(db_session, **actor, work_item_id=undo.id, task_payload={"refund_ref": reference})

    with pytest.raises(ApiError) as failure:
        submit("?")
    assert failure.value.error_code == "compensation_failed"
    db_session.rollback()  # the failed request ends; the recovery point is already committed
    assert workflow.get_instance_detail_for_designer(
        db_session, tenant_id=tenant.id, process_instance_id=instance.id
    )["has_failed_cancel"] is True

    instance_id = instance.id
    db_session.rollback()  # a retry starts its own transaction
    workflow.retry_instance(db_session, **actor, process_instance_id=instance_id)
    assert submit("R-1").status == "cancelled"


_SUBMITTED_VALUES_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="http://x">
  <bpmn:process id="submitted_values" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:userTask id="ask" />
    <bpmn:scriptTask id="discount"><bpmn:script>amount = 80</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="review" />
    <bpmn:scriptTask id="check"><bpmn:script>seen = amount</bpmn:script></bpmn:scriptTask>
    <bpmn:userTask id="last" />
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="ask" />
    <bpmn:sequenceFlow id="f2" sourceRef="ask" targetRef="discount" />
    <bpmn:sequenceFlow id="f3" sourceRef="discount" targetRef="review" />
    <bpmn:sequenceFlow id="f4" sourceRef="review" targetRef="check" />
    <bpmn:sequenceFlow id="f5" sourceRef="check" targetRef="last" />
    <bpmn:sequenceFlow id="f6" sourceRef="last" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>"""


def _submit_pending_task(db_session, tenant, user, payload):
    (task,) = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    workflow.claim(db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id)
    workflow.complete(
        db_session, tenant_id=tenant.id, work_item_id=task.id, user_id=user.id, task_payload=payload
    )
    db_session.expire_all()


def test_script_change_to_a_submitted_value_survives_later_forms(db_session, tmp_path, monkeypatch):
    """Every completion used to write all submitted values back, so the review
    form undid the discount."""
    tenant, user, instance, _task = _start_first_task(db_session, tmp_path, monkeypatch, _SUBMITTED_VALUES_BPMN)

    _submit_pending_task(db_session, tenant, user, {"amount": 100})
    _submit_pending_task(db_session, tenant, user, {"note": "ok"})

    (task,) = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    data = _pending_form_values(db_session, tenant, task)
    assert (data["seen"], data["amount"]) == (80, 80)


def _pending_form_values(db_session, tenant, task):
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend import human_task

    return human_task.form_schema_for_task(
        db_session, tenant_id=tenant.id, work_item=db_session.get(WorkItemModel, task.id)
    )["values"]


def test_submitted_values_keep_their_type_and_length(db_session, tmp_path, monkeypatch):
    """Values used to pass through 255 characters of text: "123" came back as a
    number, and a long list as a cut string."""
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel

    form = {
        "reference": "123",
        "flag": "True",
        "blank": None,
        "agreed": False,
        "text": "x" * 5000,
        "rows": [{"id": str(i), "ok": True} for i in range(200)],
    }
    tenant, user, instance, _task = _start_first_task(db_session, tmp_path, monkeypatch, _SUBMITTED_VALUES_BPMN)

    _submit_pending_task(db_session, tenant, user, form)

    data = workflow._process_data(db_session, tenant_id=tenant.id, process_instance_id=instance.id)
    assert {key: data[key] for key in form} == form
    stored = db_session.query(ProcessInstanceMetadataModel).filter_by(process_instance_id=instance.id)
    assert max(len(row.value) for row in stored) == 255


def test_engine_keys_in_a_form_are_dropped_and_never_shown(db_session, tmp_path, monkeypatch):
    """Core keeps its bookkeeping in process and task data under __m8f keys. They
    must stay out of forms and task views, and a caller must not set them."""
    from sqlalchemy import select

    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from m8flow_core.models.task import TaskModel

    tenant, user, instance, _task = _start_first_task(db_session, tmp_path, monkeypatch, _SUBMITTED_VALUES_BPMN)

    _submit_pending_task(db_session, tenant, user, {"a": 1, "__m8f_applied:a": "x", "__m8f_other": "y"})

    stored = db_session.query(ProcessInstanceMetadataModel).filter_by(process_instance_id=instance.id)
    assert {row.key for row in stored} == {"a"}
    (review,) = workflow.list_pending_tasks(db_session, tenant_id=tenant.id, user_id=user.id)
    shown = [_pending_form_values(db_session, tenant, review)] + [
        workflow.get_instance_task_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid=guid
        )["data"]
        for guid in db_session.scalars(select(TaskModel.guid).where(TaskModel.process_instance_id == instance.id))
    ]
    assert any(values.get("a") == 1 for values in shown)
    assert not [key for values in shown for key in values if key.startswith("__m8f")]


def test_engine_keys_of_start_data_are_never_shown(db_session, tmp_path, monkeypatch):
    """Start data sits on the start task itself, not in the serialized state."""
    from sqlalchemy import select

    from m8flow_core.models.task import TaskModel

    tenant, user, _instance, _task = _start_first_task(db_session, tmp_path, monkeypatch, _SUBMITTED_VALUES_BPMN)
    instance = workflow.start(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        process_model_identifier="p/task_data_round_trip",
        submission_metadata={"note": "hi", "__m8f_other": "y"},
    )

    shown = [
        workflow.get_instance_task_for_designer(
            db_session, tenant_id=tenant.id, process_instance_id=instance.id, task_guid=guid
        )["data"]
        for guid in db_session.scalars(select(TaskModel.guid).where(TaskModel.process_instance_id == instance.id))
    ]
    assert any(values.get("note") == "hi" for values in shown)
    assert not [key for values in shown for key in values if key.startswith("__m8f")]
