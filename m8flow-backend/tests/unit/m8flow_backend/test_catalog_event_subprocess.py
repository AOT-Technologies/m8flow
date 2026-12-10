# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Event subprocess support in the catalog save guard.

The catalog accepts event subprocesses whose start events are non-interrupting
timers or error, escalation or signal events, and rejects the rest.
"""

from __future__ import annotations

import pytest

from m8flow_backend import catalog
from m8flow_backend.catalog import versioned
from m8flow_backend.errors import ApiError


def _bpmn(start_event: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Defs" targetNamespace="x">
  <bpmn:signal id="Notice" name="Notice" />
  <bpmn:process id="P" isExecutable="true">
    <bpmn:startEvent id="Start" />
    <bpmn:subProcess id="Reminder" triggeredByEvent="true">
      {start_event}
    </bpmn:subProcess>
  </bpmn:process>
</bpmn:definitions>"""


TIMER = '<bpmn:timerEventDefinition><bpmn:timeDuration>"PT5S"</bpmn:timeDuration></bpmn:timerEventDefinition>'


NON_INTERRUPTING_TIMER = f'<bpmn:startEvent id="EspStart" isInterrupting="false">{TIMER}</bpmn:startEvent>'


@pytest.mark.parametrize(
    "start_event",
    [
        pytest.param(NON_INTERRUPTING_TIMER, id="one-timer"),
        pytest.param(
            NON_INTERRUPTING_TIMER
            + f'<bpmn:startEvent id="EspStart2" isInterrupting="false">{TIMER}</bpmn:startEvent>',
            id="two-timers",
        ),
        pytest.param(
            NON_INTERRUPTING_TIMER
            + '<bpmn:startEvent id="EspStart2" isInterrupting="false"><bpmn:errorEventDefinition /></bpmn:startEvent>',
            id="timer-and-error",
        ),
        *[
            pytest.param(
                f'<bpmn:startEvent id="EspStart"{flag}>'
                '<bpmn:signalEventDefinition signalRef="Notice" /></bpmn:startEvent>',
                id=f"signal-{label}",
            )
            for label, flag in [
                ("default-interrupting", ""),
                ("interrupting", ' isInterrupting="true"'),
                ("non-interrupting", ' isInterrupting="false"'),
            ]
        ],
    ],
)
def test_supported_event_subprocess_is_accepted(start_event):
    catalog._reject_unsupported_constructs(_bpmn(start_event))


@pytest.mark.parametrize(
    "start_event",
    [
        pytest.param(f'<bpmn:startEvent id="EspStart">{TIMER}</bpmn:startEvent>', id="interrupting-timer"),
        pytest.param(
            '<bpmn:startEvent id="EspStart"><bpmn:conditionalEventDefinition /></bpmn:startEvent>',
            id="conditional",
        ),
        pytest.param('<bpmn:startEvent id="EspStart" />', id="no-definition"),
        pytest.param(
            '<bpmn:startEvent id="EspStart"><bpmn:signalEventDefinition />'
            '<bpmn:errorEventDefinition /></bpmn:startEvent>', id="multiple-definitions",
        ),
        pytest.param("", id="no-start-event"),
    ],
)
def test_other_event_subprocesses_are_rejected(start_event, monkeypatch):
    monkeypatch.setattr(catalog, "_core_runs_event_subprocess_start_variants", lambda: False)
    with pytest.raises(ApiError) as excinfo:
        catalog._reject_unsupported_constructs(_bpmn(start_event))
    assert excinfo.value.status_code == 400
    assert "non-interrupting timer" in excinfo.value.message


@pytest.mark.parametrize(
    "start_event",
    [
        pytest.param(
            '<bpmn:startEvent id="EspStart"><bpmn:conditionalEventDefinition /></bpmn:startEvent>',
            id="conditional-without-condition",
        ),
        pytest.param('<bpmn:startEvent id="EspStart" />', id="no-definition"),
        pytest.param(
            '<bpmn:startEvent id="EspStart"><bpmn:signalEventDefinition />'
            '<bpmn:errorEventDefinition /></bpmn:startEvent>', id="multiple-definitions",
        ),
        pytest.param("", id="no-start-event"),
    ],
)
def test_invalid_event_subprocesses_are_rejected_on_a_core_with_the_new_starts(start_event, monkeypatch):
    monkeypatch.setattr(catalog, "_core_runs_event_subprocess_start_variants", lambda: True)
    with pytest.raises(ApiError) as excinfo:
        catalog._reject_unsupported_constructs(_bpmn(start_event))
    assert excinfo.value.status_code == 400
    assert "Multiple / Parallel Multiple" in excinfo.value.message


@pytest.mark.parametrize("flag", ["", ' isInterrupting="true"', ' isInterrupting="false"'])
@pytest.mark.parametrize("name", ["", ' name=""', ' name="   "'])
@pytest.mark.parametrize("validate", [catalog._reject_unsupported_constructs, versioned.validate_bpmn])
def test_signal_start_without_reference_or_name_is_rejected(flag, name, validate):
    xml = _bpmn(
        f'<bpmn:startEvent id="EspStart"{flag}{name}>'
        '<bpmn:signalEventDefinition /></bpmn:startEvent>'
    )
    with pytest.raises(ApiError) as excinfo:
        validate(xml)
    assert excinfo.value.status_code == 400
    assert excinfo.value.error_code == "unsupported_bpmn"


@pytest.mark.parametrize("flag", ["", ' isInterrupting="true"', ' isInterrupting="false"'])
def test_named_signal_start_without_reference_is_accepted(flag):
    xml = _bpmn(
        f'<bpmn:startEvent id="EspStart" name="Notice"{flag}>'
        '<bpmn:signalEventDefinition /></bpmn:startEvent>'
    )
    catalog._reject_unsupported_constructs(xml)
    versioned.validate_bpmn(xml)


@pytest.mark.parametrize("reference", ["", "   "])
def test_empty_signal_reference_does_not_use_start_name(reference):
    xml = _bpmn(
        '<bpmn:startEvent id="EspStart" name="Notice">'
        f'<bpmn:signalEventDefinition signalRef="{reference}" /></bpmn:startEvent>'
    )
    with pytest.raises(ApiError) as excinfo:
        catalog._reject_unsupported_constructs(xml)
    assert excinfo.value.status_code == 400
    assert excinfo.value.error_code == "unsupported_bpmn"
