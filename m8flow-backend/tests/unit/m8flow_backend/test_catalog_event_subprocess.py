"""Event subprocess support in the catalog save guard.

The catalog accepts event subprocesses whose start events are non-interrupting
timers or error, escalation or signal events, and rejects the rest.
"""

from __future__ import annotations

import pytest

from m8flow_backend import catalog
from m8flow_backend.errors import ApiError


def _bpmn(start_event: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Defs" targetNamespace="x">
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
def test_other_event_subprocesses_are_rejected(start_event):
    with pytest.raises(ApiError) as excinfo:
        catalog._reject_unsupported_constructs(_bpmn(start_event))
    assert excinfo.value.status_code == 400
    assert "non-interrupting timer" in excinfo.value.message
