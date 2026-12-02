from __future__ import annotations

import importlib
import sys
import types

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

    with pytest.raises(ApiError, match="error, escalation, signal, message and non-interrupting timer"):
        _reject_unsupported_constructs(xml)


def test_catalog_rejects_event_subprocess_start_without_one_supported_definition(old_core) -> None:
    xml = '''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="CatchStart" />
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''

    with pytest.raises(ApiError, match="error, escalation, signal, message and non-interrupting timer"):
        _reject_unsupported_constructs(xml)


def test_catalog_rejects_message_event_subprocess_when_core_cannot_deliver(monkeypatch) -> None:
    from m8flow_backend import catalog

    monkeypatch.setattr(catalog, "_core_delivers_boundary_and_event_subprocess_messages", lambda: False)
    xml = '''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="MessageStart"><bpmn:messageEventDefinition /></bpmn:startEvent>
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''

    with pytest.raises(ApiError, match="error, escalation, signal, message and non-interrupting timer"):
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
        "<bpmn:conditionalEventDefinition><bpmn:documentation>fires when the order is cancelled"
        "</bpmn:documentation><bpmn:condition /></bpmn:conditionalEventDefinition>",
    ],
    ids=[
        "two-timers", "two-conditions", "with-message", "with-error", "signal-without-ref",
        "empty-condition", "documentation-only-condition",
    ],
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


RUNTIME = "m8flow_core.services.event_subprocess_runtime"


def _install_runtime(monkeypatch, module) -> None:
    """Make importing the core runtime module return ``module`` (None: ImportError)."""
    monkeypatch.setitem(sys.modules, RUNTIME, module)


def test_core_without_the_runtime_counts_as_an_older_core(monkeypatch) -> None:
    _install_runtime(monkeypatch, None)  # the import raises ImportError
    assert catalog._core_runs_event_subprocess_start_variants() is False
    with pytest.raises(ApiError, match="non-interrupting timer"):
        _reject_unsupported_constructs(event_subprocess('isInterrupting="true"', TIMER))


def test_core_with_the_module_but_not_its_runtime_counts_as_an_older_core(monkeypatch) -> None:
    _install_runtime(monkeypatch, types.ModuleType(RUNTIME))  # no advance_event_subprocesses
    assert catalog._core_runs_event_subprocess_start_variants() is False
    with pytest.raises(ApiError, match="non-interrupting timer"):
        _reject_unsupported_constructs(event_subprocess("", CONDITION))


def test_core_with_the_runtime_entry_point_runs_the_new_starts(monkeypatch) -> None:
    runtime = types.ModuleType(RUNTIME)
    runtime.advance_event_subprocesses = lambda workflow: False
    _install_runtime(monkeypatch, runtime)
    assert catalog._core_runs_event_subprocess_start_variants() is True
    _reject_unsupported_constructs(event_subprocess("", CONDITION))


def test_capability_matches_the_installed_core() -> None:
    """Core is imported in-process, so the check reads the core that runs the model."""
    try:
        runtime = importlib.import_module(RUNTIME)
    except ImportError:
        expected = False
    else:
        expected = callable(getattr(runtime, "advance_event_subprocesses", None))
    assert catalog._core_runs_event_subprocess_start_variants() is expected


# Multiple (any trigger) and Parallel Multiple (all triggers) are both supported;
# parallelMultiple only picks which. The same combination rules apply to both forms.
PARALLEL_FORMS = pytest.mark.parametrize(
    "parallel",
    ["", 'parallelMultiple="false"', 'parallelMultiple="true"'],
    ids=["multiple-default", "multiple-explicit", "parallel-multiple"],
)


@PARALLEL_FORMS
@pytest.mark.parametrize(
    "definitions",
    [SIGNAL + TIMER, SIGNAL + CONDITION, TIMER + CONDITION, SIGNAL + TIMER + CONDITION],
    ids=["signal-timer", "signal-condition", "timer-condition", "signal-timer-condition"],
)
def test_multiple_and_parallel_multiple_accept_the_same_combinations(
    new_core, parallel: str, definitions: str
) -> None:
    _reject_unsupported_constructs(event_subprocess(f'isInterrupting="true" {parallel}', definitions))


@PARALLEL_FORMS
@pytest.mark.parametrize(
    "definitions",
    [
        TIMER + TIMER,
        CONDITION + CONDITION,
        SIGNAL + "<bpmn:messageEventDefinition />",
        SIGNAL + "<bpmn:escalationEventDefinition />",
        '<bpmn:signalEventDefinition />' + CONDITION,
    ],
    ids=["two-timers", "two-conditions", "with-message", "with-escalation", "signal-without-ref"],
)
def test_multiple_and_parallel_multiple_reject_the_same_combinations(
    new_core, parallel: str, definitions: str
) -> None:
    with pytest.raises(ApiError, match="Multiple / Parallel Multiple of signals"):
        _reject_unsupported_constructs(event_subprocess(f'isInterrupting="false" {parallel}', definitions))


def test_core_capability_check_treats_an_uninspectable_core_as_older(monkeypatch) -> None:
    """A failing core import must still give a BPMN validation error, not a server error."""
    import sys

    import m8flow_core.services

    from m8flow_backend import catalog

    # A None entry makes the import raise ImportError once the loaded attribute is gone.
    monkeypatch.delattr(m8flow_core.services, "message_registry", raising=False)
    monkeypatch.setitem(sys.modules, "m8flow_core.services.message_registry", None)
    assert catalog._core_delivers_boundary_and_event_subprocess_messages() is False
    xml = '''<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
      <bpmn:process id="P">
        <bpmn:subProcess id="EventSub" triggeredByEvent="true">
          <bpmn:startEvent id="MessageStart"><bpmn:messageEventDefinition /></bpmn:startEvent>
        </bpmn:subProcess>
      </bpmn:process>
    </bpmn:definitions>'''
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
