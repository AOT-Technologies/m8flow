# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Conditional start events on a process pass catalog validation.

m8flow-core watches the process model's facts and starts an instance when the
condition becomes true, so the catalog no longer rejects these starts.
"""

from __future__ import annotations

import pytest

from m8flow_backend import catalog, workflow
from m8flow_backend.catalog import versioned
from m8flow_backend.errors import ApiError

CONDITION = (
    '<bpmn:conditionalEventDefinition><bpmn:condition xsi:type="bpmn:tFormalExpression">'
    "stock_level &lt; reorder_level</bpmn:condition></bpmn:conditionalEventDefinition>"
)
TIMER = '<bpmn:timerEventDefinition><bpmn:timeCycle>"R/PT24H"</bpmn:timeCycle></bpmn:timerEventDefinition>'
CONDITIONAL_START = f'<bpmn:startEvent id="StockLow">{CONDITION}</bpmn:startEvent>'


def _process(starts: str, process_id: str = "Reorder") -> str:
    return f'<bpmn:process id="{process_id}" isExecutable="true">{starts}<bpmn:userTask id="{process_id}Task" /></bpmn:process>'


def _bpmn(body: str) -> str:
    return (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" id="Defs" targetNamespace="x">'
        f"{body}</bpmn:definitions>"
    )


ACCEPTED = [
    pytest.param(_bpmn(_process(CONDITIONAL_START)), id="single"),
    pytest.param(_bpmn(_process('<bpmn:startEvent id="Manual" />' + CONDITIONAL_START)), id="alongside-none-start"),
    pytest.param(
        _bpmn(_process(f'<bpmn:startEvent id="StockLow">{TIMER}{CONDITION}</bpmn:startEvent>')),
        id="multiple-start",
    ),
    pytest.param(
        _bpmn(
            '<bpmn:collaboration id="Supply">'
            '<bpmn:participant id="RetailerPool" processRef="Retailer" />'
            '<bpmn:participant id="SupplierPool" processRef="Supplier" />'
            "</bpmn:collaboration>"
            + _process('<bpmn:startEvent id="Manual" />', "Retailer")
            + _process(CONDITIONAL_START, "Supplier")
        ),
        id="collaboration-participant",
    ),
]


@pytest.mark.parametrize("validate", [catalog._reject_unsupported_constructs, versioned.validate_bpmn])
@pytest.mark.parametrize("xml", ACCEPTED)
def test_conditional_start_on_a_process_is_accepted(xml, validate):
    validate(xml)


@pytest.mark.parametrize("validate", [catalog._reject_unsupported_constructs, versioned.validate_bpmn])
def test_other_process_starts_are_accepted(validate):
    validate(_bpmn(_process(f'<bpmn:startEvent id="Manual" /><bpmn:startEvent id="Daily">{TIMER}</bpmn:startEvent>')))


CALL = '<bpmn:callActivity id="Call" calledElement="Kid" />'


@pytest.mark.parametrize("call", [CALL, f'<bpmn:subProcess id="Sub">{CALL}</bpmn:subProcess>'])
def test_a_conditional_start_with_a_call_activity_is_refused(call):
    root = versioned.validate_bpmn(_bpmn(_process(CONDITIONAL_START + call)))  # A draft still saves.
    with pytest.raises(ApiError, match="'StockLow' can't start process 'Reorder'.*Call Activity 'Call'") as refused:
        workflow._reject_conditional_start_calls(root)
    assert refused.value.error_code == "unsupported_bpmn"


@pytest.mark.parametrize("body", [
    pytest.param(_process('<bpmn:startEvent id="Manual" />' + CALL), id="no-conditional-start"),
    pytest.param(
        _process(CONDITIONAL_START) + _process('<bpmn:startEvent id="Manual" />' + CALL, "Other"),
        id="another-pool-calls",
    ),
])
def test_other_call_activities_are_not_refused(body):
    workflow._reject_conditional_start_calls(versioned.validate_bpmn(_bpmn(body)))
