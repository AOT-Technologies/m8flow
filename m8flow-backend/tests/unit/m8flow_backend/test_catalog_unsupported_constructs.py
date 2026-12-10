# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

import importlib.metadata

import pytest

from m8flow_core import api
from m8flow_core.errors import ValidationError

from m8flow_backend import catalog
from m8flow_backend.catalog import _reject_unsupported_constructs
from m8flow_backend.errors import ApiError


@pytest.mark.parametrize("qualified", [False, True])
def test_signal_catch_after_event_gateway_is_rejected_before_deployment(qualified):
    prefix = "local:" if qualified else ""
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:local="urn:signals" targetNamespace="urn:signals">'
        '<signal id="resolved" name="resolved"/><process id="process" isExecutable="true">'
        '<eventBasedGateway id="wait"/><intermediateCatchEvent id="catch">'
        '<signalEventDefinition signalRef="resolved"/></intermediateCatchEvent>'
        f'<sequenceFlow id="flow" sourceRef="{prefix}wait" targetRef="{prefix}catch"/>'
        '</process></definitions>'
    )
    with pytest.raises(ApiError, match="Signal catches after event-based gateways") as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


@pytest.mark.parametrize(("gateway", "catch", "references", "namespace", "reject"), [
    ("wait", "catch", 'sourceRef="a:wait" targetRef="b:catch"', 'xmlns:a="urn:signals" xmlns:b="urn:signals"', True),
    ("wait", "catch", 'sourceRef="other:wait" targetRef="other:catch"', 'xmlns:other="urn:other"', False),
    ("wait", "catch", 'sourceRef="unknown:wait" targetRef="unknown:catch"', '', False),
    ("literal:wait", "literal:catch", 'sourceRef="literal:wait" targetRef="literal:catch"', '', True),
    ("wait", "catch", 'sourceRef="local:wait" targetRef="local:catch"', 'xmlns:local="urn:other"', False),
])
def test_signal_gateway_guard_respects_exact_ids_and_scoped_qnames(gateway, catch, references, namespace, reject):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:local="urn:signals" targetNamespace="urn:signals">'
        '<process id="process" isExecutable="true">'
        f'<eventBasedGateway id="{gateway}"/><intermediateCatchEvent id="{catch}">'
        '<signalEventDefinition signalRef="resolved"/></intermediateCatchEvent>'
        f'<sequenceFlow id="flow" {references} {namespace}/>'
        '</process></definitions>'
    )
    if reject:
        with pytest.raises(ApiError, match="Signal catches after event-based gateways"):
            _reject_unsupported_constructs(xml)
    else:
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize(
    ("subprocess", "namespace_declarations"),
    [
        ('<bpmn:subProcess id="sub" triggeredByEvent="true" />', ""),
        ("<bpmn:subProcess triggeredByEvent = 'true' id='sub' />", ""),
        ('<alt:subProcess id="sub" triggeredByEvent=" 1 " />', ' xmlns:alt="http://www.omg.org/spec/BPMN/20100524/MODEL"'),
    ],
    ids=["standard-form", "single-quotes-and-attribute-order", "alternate-prefix-and-xml-boolean-1"],
)
def test_event_subprocess_is_rejected_across_valid_xml_forms(subprocess, namespace_declarations, monkeypatch):
    monkeypatch.setattr(catalog, "_core_runs_event_subprocess_start_variants", lambda: False)
    monkeypatch.setattr(catalog, "_core_delivers_boundary_and_event_subprocess_messages", lambda: False)
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"'
        f"{namespace_declarations}>"
        f"<bpmn:process id='process'>{subprocess}</bpmn:process>"
        "</bpmn:definitions>"
    )

    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)

    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.message == (
        "Only error, escalation, signal and non-interrupting timer event subprocesses are supported"
    )


@pytest.mark.parametrize("value", ["false", "0", ""])
def test_regular_subprocess_is_not_rejected(value):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f"<bpmn:process id='process'><bpmn:subProcess triggeredByEvent='{value}' /></bpmn:process>"
        "</bpmn:definitions>"
    )

    _reject_unsupported_constructs(xml)


@pytest.mark.parametrize("core_supports", [True, False], ids=["core-with-multi-instance-runtime", "core-1.0.0b3"])
@pytest.mark.parametrize(
    ("value", "parallel"),
    [
        ("true", False),
        ("1", False),
        ("false", True),
        ("0", True),
        ("", True),
        (None, True),
    ],
    ids=["true", "xml-boolean-1", "false", "xml-boolean-0", "empty", "default-parallel"],
)
def test_multi_instance_completion_condition_needs_core_support_when_parallel(
    value, parallel, core_supports, monkeypatch
):
    """Core evaluates the condition after each iteration of either loop kind,
    but a core without that release can't stop a parallel loop early."""
    monkeypatch.setattr(catalog, "_core_runs_parallel_completion_conditions", lambda: core_supports)
    attribute = "" if value is None else f' isSequential="{value}"'
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        "<bpmn:process id='process'><bpmn:task id='task'>"
        f"<bpmn:multiInstanceLoopCharacteristics{attribute}>"
        "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
        "<bpmn:completionCondition>nrOfCompletedInstances &gt;= 1</bpmn:completionCondition>"
        "</bpmn:multiInstanceLoopCharacteristics></bpmn:task></bpmn:process></bpmn:definitions>"
    )

    if parallel and not core_supports:
        with pytest.raises(ApiError, match="installed core does not support completion conditions on parallel"):
            _reject_unsupported_constructs(xml)
    else:
        _reject_unsupported_constructs(xml)


def test_pinned_core_1_0_0b3_has_no_parallel_completion_conditions():
    """The pinned 1.0.0b3 predates iteration-local runtime support, so the catalog must keep rejecting them on it."""
    supported = catalog._core_runs_parallel_completion_conditions()
    assert supported is (importlib.metadata.version("m8flow-core") != "1.0.0b3")


@pytest.mark.parametrize(
    "mention",
    [
        "<!-- <messageEventDefinition id='comment-only' /> -->",
        "<bpmn:script><![CDATA[<compensateEventDefinition />]]></bpmn:script>",
        "<bpmn:documentation>&lt;correlationProperty&gt; :correlationKey</bpmn:documentation>",
    ],
    ids=["comment", "script-text", "documentation-text"],
)
def test_unsupported_construct_names_in_text_are_not_rejected(mention):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f"<bpmn:process id='process'>{mention}</bpmn:process></bpmn:definitions>"
    )

    _reject_unsupported_constructs(xml)


@pytest.mark.parametrize(
    "element",
    [
        "<bpmn:messageEventDefinition id='unsupported' />",
        "<alternate:compensateEventDefinition xmlns:alternate='urn:bpmn-extension' />",
    ],
    ids=["standard-prefix", "alternate-prefix"],
)
def test_unsupported_construct_elements_are_rejected_regardless_of_prefix(element):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f"<bpmn:process id='process'>{element}</bpmn:process></bpmn:definitions>"
    )

    with pytest.raises(ApiError, match="Unsupported BPMN construct|Intermediate Message Catch|Message events are supported only"):
        _reject_unsupported_constructs(xml)


def _gateway_model(gateway: str) -> str:
    return (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process" isExecutable="true"><bpmn:startEvent id="start" />'
        '<bpmn:subProcess id="sub"><bpmn:' + gateway + ' id="gate" /></bpmn:subProcess>'
        "</bpmn:process></bpmn:definitions>"
    )


def test_complex_gateway_is_rejected_with_its_construct_name():
    # Core has no task spec for it and would fail only when an instance starts.
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(_gateway_model("complexGateway"))

    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400
    assert error.value.message == "Unsupported BPMN construct: complexGateway"


@pytest.mark.parametrize("gateway", ["exclusiveGateway", "inclusiveGateway", "parallelGateway", "eventBasedGateway"])
def test_supported_gateways_are_not_rejected(gateway):
    _reject_unsupported_constructs(_gateway_model(gateway))


def test_compensation_validation_handles_core_error_without_api_alias(monkeypatch):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process"><bpmn:endEvent id="cancel">'
        '<bpmn:cancelEventDefinition /></bpmn:endEvent></bpmn:process></bpmn:definitions>'
    )

    def validate(bpmn_xml):
        assert bpmn_xml == xml
        raise ValidationError("Cancel end event must be inside a transaction")

    monkeypatch.setattr(api, "validate_compensation_bpmn", validate, raising=False)
    monkeypatch.delattr(api, "ValidationError", raising=False)

    with pytest.raises(ApiError, match="Cancel end event must be inside a transaction") as error:
        _reject_unsupported_constructs(xml)

    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


@pytest.mark.parametrize("event", [
    '<bpmn:task id="task" /><bpmn:boundaryEvent attachedToRef="task"><bpmn:compensateEventDefinition /></bpmn:boundaryEvent>',
    '<bpmn:intermediateThrowEvent><bpmn:compensateEventDefinition /></bpmn:intermediateThrowEvent>',
    '<bpmn:endEvent><bpmn:compensateEventDefinition /></bpmn:endEvent>',
])
def test_catalog_delegates_supported_compensation_event_types_to_core(monkeypatch, event):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<bpmn:process id="process">{event}</bpmn:process></bpmn:definitions>'
    )
    validated = []
    monkeypatch.setattr(api, "validate_compensation_bpmn", validated.append, raising=False)

    _reject_unsupported_constructs(xml)

    assert validated == [xml]


def test_compensation_scan_skips_non_element_nodes(monkeypatch):
    from xml.etree import ElementTree

    from defusedxml import ElementTree as SafeElementTree

    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<!-- preserve this comment --><?example instruction?>'
        '<bpmn:process id="process"><bpmn:endEvent>'
        '<bpmn:compensateEventDefinition /></bpmn:endEvent></bpmn:process></bpmn:definitions>'
    )
    parser = SafeElementTree.DefusedXMLParser(
        target=ElementTree.TreeBuilder(insert_comments=True, insert_pis=True)
    )
    parser.feed(xml)
    root = parser.close()
    monkeypatch.setattr(SafeElementTree, "fromstring", lambda _xml: root)
    validated = []
    monkeypatch.setattr(api, "validate_compensation_bpmn", validated.append, raising=False)

    _reject_unsupported_constructs(xml)

    assert validated == [xml]


def test_catalog_rejects_compensation_start_before_core_validation(monkeypatch):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process"><bpmn:startEvent id="start">'
        '<bpmn:compensateEventDefinition /></bpmn:startEvent></bpmn:process></bpmn:definitions>'
    )
    validated = []
    monkeypatch.setattr(api, "validate_compensation_bpmn", validated.append, raising=False)

    with pytest.raises(ApiError, match="Compensation start events are not supported"):
        _reject_unsupported_constructs(xml)

    assert validated == []


@pytest.mark.parametrize(("construct", "message"), [
    ("conversation", "Conversations are not supported"),
    ("subConversation", "Conversations are not supported"),
    ("callConversation", "Conversations are not supported"),
    ("conversationLink", "Conversations are not supported"),
    ("conversationAssociation", "Conversations are not supported"),
    ("choreographyRef", "Choreographies are not supported"),
])
def test_catalog_rejects_conversation_and_choreography_collaboration_elements(construct, message):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<collaboration id="collab"><participant id="shop" processRef="process"/><{construct} id="node"/>'
        '</collaboration><process id="process" isExecutable="true"><startEvent id="begin"/></process></definitions>'
    )

    with pytest.raises(ApiError, match=message) as error:
        _reject_unsupported_constructs(xml)

    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


@pytest.mark.parametrize(("root_element", "message"), [
    ('<globalConversation id="quote"/>', "Conversations are not supported"),
    ('<globalChoreographyTask id="quote"/>', "Choreographies are not supported"),
    (
        '<choreography id="shipping"><choreographyTask id="order"/><subChoreography id="ship"/>'
        '<callChoreography id="pay"/></choreography>',
        "Choreographies are not supported",
    ),
])
def test_catalog_rejects_root_level_conversation_and_choreography(root_element, message):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'{root_element}<process id="process" isExecutable="true"><startEvent id="begin"/></process></definitions>'
    )

    with pytest.raises(ApiError, match=message):
        _reject_unsupported_constructs(xml)


def test_catalog_ignores_extension_elements_named_like_conversations():
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:x="urn:vendor">'
        '<process id="process" isExecutable="true"><extensionElements><x:conversation/><x:choreography/>'
        '</extensionElements><startEvent id="begin"/></process></definitions>'
    )

    _reject_unsupported_constructs(xml)


@pytest.mark.parametrize("trigger", ['triggeredByEvent="true"', 'triggeredByEvent="1"'])
def test_catalog_names_compensation_event_subprocess_before_core_validation(monkeypatch, trigger):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process" isExecutable="true"><bpmn:startEvent id="begin"/>'
        f'<bpmn:subProcess id="undo" {trigger}><bpmn:startEvent id="undo_start">'
        '<bpmn:compensateEventDefinition/></bpmn:startEvent></bpmn:subProcess></bpmn:process></bpmn:definitions>'
    )
    validated = []
    monkeypatch.setattr(api, "validate_compensation_bpmn", validated.append, raising=False)

    with pytest.raises(ApiError, match="Compensation event subprocesses are not supported") as error:
        _reject_unsupported_constructs(xml)

    assert error.value.error_code == "unsupported_bpmn"
    assert validated == []


# Starts the host otherwise supports, so only the compensation rule refuses them.
_EVENT_SUBPROCESS_STARTS = {
    "error": ("", "<bpmn:errorEventDefinition/>"),
    "timer": (
        ' isInterrupting="false"',
        "<bpmn:timerEventDefinition><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition>",
    ),
}
_COMPENSATION_HANDLER = (
    '<bpmn:startEvent id="begin"/><bpmn:task id="book"/>'
    '<bpmn:boundaryEvent id="undo_book" attachedToRef="book"><bpmn:compensateEventDefinition/></bpmn:boundaryEvent>'
    '<bpmn:task id="cancel_booking" isForCompensation="true"/>'
    '<bpmn:association id="undo_link" associationDirection="One" sourceRef="undo_book" targetRef="cancel_booking"/>'
    '<bpmn:intermediateThrowEvent id="compensate"><bpmn:compensateEventDefinition/></bpmn:intermediateThrowEvent>'
    '<bpmn:endEvent id="finish"/>'
    '<bpmn:sequenceFlow id="to_book" sourceRef="begin" targetRef="book"/>'
    '<bpmn:sequenceFlow id="to_compensate" sourceRef="book" targetRef="compensate"/>'
    '<bpmn:sequenceFlow id="to_finish" sourceRef="compensate" targetRef="finish"/>'
)
_CANCEL_TRANSACTION = (
    '<bpmn:startEvent id="begin"/><bpmn:transaction id="booking"><bpmn:startEvent id="booking_begin"/>'
    '<bpmn:endEvent id="booking_cancel"><bpmn:cancelEventDefinition/></bpmn:endEvent>'
    '<bpmn:sequenceFlow id="to_cancel" sourceRef="booking_begin" targetRef="booking_cancel"/></bpmn:transaction>'
    '<bpmn:boundaryEvent id="cancelled" attachedToRef="booking"><bpmn:cancelEventDefinition/></bpmn:boundaryEvent>'
    '<bpmn:endEvent id="finish"/><bpmn:endEvent id="after_cancel"/>'
    '<bpmn:sequenceFlow id="to_booking" sourceRef="begin" targetRef="booking"/>'
    '<bpmn:sequenceFlow id="to_finish" sourceRef="booking" targetRef="finish"/>'
    '<bpmn:sequenceFlow id="to_after_cancel" sourceRef="cancelled" targetRef="after_cancel"/>'
)


def _model_with_event_subprocess(body: str, start: str | None) -> str:
    attributes, definition = _EVENT_SUBPROCESS_STARTS.get(start or "", ("", ""))
    handler = "" if start is None else (
        f'<bpmn:subProcess id="handler" triggeredByEvent="true"><bpmn:startEvent id="handler_begin"{attributes}>'
        f'{definition}</bpmn:startEvent><bpmn:endEvent id="handler_finish"/>'
        '<bpmn:sequenceFlow id="handler_flow" sourceRef="handler_begin" targetRef="handler_finish"/></bpmn:subProcess>'
    )
    return (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<bpmn:process id="process" isExecutable="true">{body}{handler}</bpmn:process></bpmn:definitions>'
    )


@pytest.mark.parametrize("body", [_COMPENSATION_HANDLER, _CANCEL_TRANSACTION], ids=["compensation", "cancel"])
@pytest.mark.parametrize("start", ["error", "timer"])
def test_catalog_rejects_any_event_subprocess_in_a_compensation_model(body, start):
    with pytest.raises(ApiError, match="Event subprocesses in compensation models are unsupported") as error:
        _reject_unsupported_constructs(_model_with_event_subprocess(body, start))

    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


@pytest.mark.parametrize("body", [_COMPENSATION_HANDLER, _CANCEL_TRANSACTION], ids=["compensation", "cancel"])
def test_catalog_accepts_a_compensation_model_without_event_subprocesses(body):
    _reject_unsupported_constructs(_model_with_event_subprocess(body, None))
