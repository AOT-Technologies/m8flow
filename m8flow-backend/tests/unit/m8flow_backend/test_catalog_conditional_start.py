"""Conditional start events placed directly on a process are rejected on save.

Nothing watches such a condition, so no instance would ever start, and a manual
start fails evaluating the condition against an empty instance.
"""

from __future__ import annotations

import pytest

from m8flow_backend import catalog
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


REJECTED = [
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
@pytest.mark.parametrize("xml", REJECTED)
def test_conditional_start_on_a_process_is_rejected(xml, validate):
    with pytest.raises(ApiError) as excinfo:
        validate(xml)
    assert excinfo.value.status_code == 400
    assert excinfo.value.error_code == "unsupported_bpmn"
    assert "StockLow" in excinfo.value.message
    assert "Conditional start events on a process are not supported" in excinfo.value.message


@pytest.mark.parametrize("validate", [catalog._reject_unsupported_constructs, versioned.validate_bpmn])
def test_other_process_starts_are_accepted(validate):
    validate(_bpmn(_process(f'<bpmn:startEvent id="Manual" /><bpmn:startEvent id="Daily">{TIMER}</bpmn:startEvent>')))
