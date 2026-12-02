from __future__ import annotations

import pytest

from m8flow_backend import catalog
from m8flow_backend.catalog import _reject_unsupported_constructs
from m8flow_backend.errors import ApiError

TIMER = "<bpmn:timerEventDefinition><bpmn:timeDuration>'PT1H'</bpmn:timeDuration></bpmn:timerEventDefinition>"
CONDITION = (
    "<bpmn:conditionalEventDefinition><bpmn:condition>cancel == 'yes'</bpmn:condition>"
    "</bpmn:conditionalEventDefinition>"
)
SIGNAL = '<bpmn:signalEventDefinition signalRef="Sig_alert" />'


def event_subprocess(start_attributes: str, definitions: str) -> str:
    return f'''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:signal id="Sig_alert" name="Alert" />
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="CatchStart" {start_attributes}>{definitions}</bpmn:startEvent>
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''


@pytest.fixture()
def new_core(monkeypatch):
    monkeypatch.setattr(catalog, "_core_runs_event_subprocess_start_variants", lambda: True)


@pytest.fixture()
def old_core(monkeypatch):
    monkeypatch.setattr(catalog, "_core_runs_event_subprocess_start_variants", lambda: False)


@pytest.mark.parametrize("trigger", ["errorEventDefinition", "escalationEventDefinition"])
def test_catalog_accepts_error_and_escalation_event_subprocesses(trigger: str) -> None:
    xml = f'''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="CatchStart"><bpmn:{trigger} /></bpmn:startEvent>
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''

    _reject_unsupported_constructs(xml)


def test_catalog_rejects_other_event_subprocess_triggers(old_core) -> None:
    xml = '''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="TimerStart"><bpmn:timerEventDefinition /></bpmn:startEvent>
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''

    with pytest.raises(ApiError, match="error, escalation, signal and non-interrupting timer"):
        _reject_unsupported_constructs(xml)


def test_catalog_rejects_event_subprocess_start_without_one_supported_definition(old_core) -> None:
    xml = '''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="CatchStart" />
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''

    with pytest.raises(ApiError, match="error, escalation, signal and non-interrupting timer"):
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize(
    ("attributes", "definitions"),
    [
        ('isInterrupting="true"', TIMER),
        ("", TIMER),
        ('isInterrupting="true"', CONDITION),
        ('isInterrupting="false"', CONDITION),
        ('isInterrupting="true"', SIGNAL + TIMER),
        ('isInterrupting="false"', TIMER + CONDITION),
        ('isInterrupting="true" parallelMultiple="true"', SIGNAL + CONDITION),
        ('isInterrupting="false" parallelMultiple="true"', TIMER + CONDITION),
        ('parallelMultiple="true"', SIGNAL + SIGNAL.replace("Sig_alert", "Sig_other")),
    ],
    ids=[
        "interrupting-timer",
        "default-interrupting-timer",
        "interrupting-conditional",
        "non-interrupting-conditional",
        "multiple-signal-or-timer",
        "multiple-timer-or-condition",
        "parallel-multiple-signal-and-condition",
        "parallel-multiple-timer-and-condition",
        "parallel-multiple-two-signals",
    ],
)
def test_catalog_accepts_new_event_subprocess_starts_on_a_core_that_runs_them(
    new_core, attributes: str, definitions: str
) -> None:
    _reject_unsupported_constructs(event_subprocess(attributes, definitions))


@pytest.mark.parametrize(
    "definitions",
    [
        TIMER + TIMER,
        CONDITION + CONDITION,
        SIGNAL + "<bpmn:messageEventDefinition />",
        SIGNAL + "<bpmn:errorEventDefinition />",
        '<bpmn:signalEventDefinition />' + TIMER,
        "<bpmn:conditionalEventDefinition><bpmn:condition> </bpmn:condition></bpmn:conditionalEventDefinition>",
    ],
    ids=["two-timers", "two-conditions", "with-message", "with-error", "signal-without-ref", "empty-condition"],
)
def test_catalog_rejects_unsupported_event_subprocess_start_combinations(new_core, definitions: str) -> None:
    with pytest.raises(ApiError, match="Multiple / Parallel Multiple of signals"):
        _reject_unsupported_constructs(event_subprocess('isInterrupting="true"', definitions))


@pytest.mark.parametrize(
    ("attributes", "definitions"),
    [
        ('isInterrupting="true"', TIMER),
        ('isInterrupting="false"', CONDITION),
        ('isInterrupting="true"', SIGNAL + TIMER),
        ('parallelMultiple="true"', SIGNAL + CONDITION),
    ],
    ids=["interrupting-timer", "conditional", "multiple", "parallel-multiple"],
)
def test_catalog_keeps_rejecting_new_event_subprocess_starts_on_an_older_core(
    old_core, attributes: str, definitions: str
) -> None:
    with pytest.raises(ApiError, match="error, escalation, signal and non-interrupting timer"):
        _reject_unsupported_constructs(event_subprocess(attributes, definitions))


def test_catalog_still_accepts_non_interrupting_timer_on_an_older_core(old_core) -> None:
    _reject_unsupported_constructs(event_subprocess('isInterrupting="false"', TIMER))


def test_core_without_the_runtime_counts_as_an_older_core(monkeypatch) -> None:
    def missing(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(catalog.importlib.util, "find_spec", missing)
    assert catalog._core_runs_event_subprocess_start_variants() is False
