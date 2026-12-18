# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

from m8flow_backend import catalog
from m8flow_backend.errors import ApiError

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "receive_tasks"
SAMPLES = ["row47-receive-task-correlation.bpmn", "row47b-receive-task-simple.bpmn"]


@pytest.mark.parametrize("sample", SAMPLES)
def test_receive_tasks_fail_closed_on_an_older_core(sample, monkeypatch):
    monkeypatch.setattr(catalog, "_core_delivers_receive_task_messages", lambda: False)
    with pytest.raises(ApiError, match="installed core does not support external Receive Task"):
        catalog._reject_unsupported_constructs((FIXTURES / sample).read_text(encoding="utf-8"))


@pytest.mark.skipif(not catalog._core_delivers_receive_task_messages(), reason="requires receive-task core release")
@pytest.mark.parametrize("sample", SAMPLES)
def test_original_receive_task_samples_validate(sample):
    catalog._reject_unsupported_constructs((FIXTURES / sample).read_text(encoding="utf-8"))


@pytest.mark.skipif(not catalog._core_delivers_receive_task_messages(), reason="requires receive-task core release")
def test_receive_task_correlation_is_validated_without_message_event_definitions():
    xml = (FIXTURES / SAMPLES[0]).read_text(encoding="utf-8")
    with pytest.raises(ApiError, match="correlation key.*missing"):
        catalog._reject_unsupported_constructs(xml.replace('correlationKeyRef="CorrelationKey_row47"', 'correlationKeyRef="missing"'))


@pytest.mark.skipif(not catalog._core_delivers_receive_task_messages(), reason="requires receive-task core release")
def test_receive_tasks_in_multi_executable_pool_collaborations_are_rejected():
    xml = (FIXTURES.parent / "order-fulfilment-collaboration.bpmn").read_text(encoding="utf-8")
    xml = xml.replace('<bpmn:userTask id="ApproveOrder" name="Approve order"/>',
                      '<bpmn:receiveTask id="ApproveOrder" messageRef="NewOrder"/>')
    with pytest.raises(ApiError, match="External Receive Task messages require a single-process definition") as error:
        catalog._reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400
