# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

import importlib.metadata
from pathlib import Path

import pytest

from m8flow_core import api
from m8flow_core.errors import ValidationError

from m8flow_backend import catalog
from m8flow_backend.catalog import _reject_unsupported_constructs
from m8flow_backend.errors import ApiError
from m8flow_backend.workflow.data_stores import DatabaseDataStoreProvider

EVENT_GATEWAY_SAMPLE = (
    Path(__file__).resolve().parents[2] / "fixtures/event_gateway/row63-event-gateway-message-timer.bpmn"
)


@pytest.mark.parametrize("qualified", [False, True])
def test_signal_catch_after_event_gateway_is_accepted(qualified):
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
    _reject_unsupported_constructs(xml)


def test_external_message_catch_after_event_gateway_is_accepted():
    _reject_unsupported_constructs(EVENT_GATEWAY_SAMPLE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("attributes", "kind"), [
    ('instantiate="true"', "an instantiating"),
    ('instantiate=" 1 "', "an instantiating"),
    ('eventGatewayType="Parallel"', "a parallel"),
    ('instantiate="true" eventGatewayType="Parallel"', "a parallel"),
])
def test_unsupported_event_gateway_types_are_named_on_save(attributes, kind):
    sample = EVENT_GATEWAY_SAMPLE.read_text(encoding="utf-8")
    xml = sample.replace("<bpmn:eventBasedGateway ", f"<bpmn:eventBasedGateway {attributes} ")
    assert xml != sample
    with pytest.raises(ApiError, match=f"is {kind} event-based gateway, which is not supported") as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


def test_event_gateway_type_is_reported_before_message_problems():
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<message id="order" name="order"/><process id="process" isExecutable="true">'
        '<eventBasedGateway id="wait" instantiate="true"/><intermediateCatchEvent id="catch">'
        '<messageEventDefinition messageRef="order"/></intermediateCatchEvent>'
        '<sequenceFlow id="flow" sourceRef="wait" targetRef="catch"/></process></definitions>'
    )
    with pytest.raises(ApiError, match="'wait' is an instantiating event-based gateway"):
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize("attributes", ['instantiate="false"', 'instantiate="0"', 'eventGatewayType="Exclusive"'])
def test_explicitly_exclusive_event_gateway_is_accepted(attributes):
    _reject_unsupported_constructs(
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<process id="process"><eventBasedGateway id="wait" {attributes}/></process></definitions>'
    )


@pytest.mark.parametrize("attributes", ['instantiate="true"', 'eventGatewayType="Parallel"'])
def test_event_gateway_type_rule_leaves_existing_releases_alone(attributes):
    _reject_unsupported_constructs(
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<process id="process"><eventBasedGateway id="wait" {attributes}/></process></definitions>',
        authoring=False,
    )


def test_receive_task_after_event_gateway_is_rejected():
    xml = EVENT_GATEWAY_SAMPLE.read_text(encoding="utf-8")
    start = xml.index('<bpmn:intermediateCatchEvent id="Catch_payment"')
    end = xml.index("</bpmn:intermediateCatchEvent>", start) + len("</bpmn:intermediateCatchEvent>")
    receive = '<bpmn:receiveTask id="Catch_payment" messageRef="Message_row63" />'
    with pytest.raises(ApiError, match="cannot target a Receive Task") as error:
        _reject_unsupported_constructs(xml[:start] + receive + xml[end:])
    assert error.value.error_code == "unsupported_bpmn"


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


@pytest.mark.parametrize("gateway", [
    "exclusiveGateway", "inclusiveGateway", "parallelGateway", "complexGateway", "eventBasedGateway",
])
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


def test_catalog_delegates_compensation_start_placement_to_core(monkeypatch):
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process"><bpmn:startEvent id="start">'
        '<bpmn:compensateEventDefinition /></bpmn:startEvent></bpmn:process></bpmn:definitions>'
    )
    validated = []

    def validate(source):
        validated.append(source)
        raise ValidationError("Compensation start must belong to a supported event subprocess")

    monkeypatch.setattr(api, "validate_compensation_bpmn", validate, raising=False)

    with pytest.raises(ApiError, match="Compensation start must belong"):
        _reject_unsupported_constructs(xml)

    assert validated == [xml]


@pytest.mark.parametrize("qualified", [False, True])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("timer_count", [0, 1, 2])
def test_gateway_timer_limit_is_per_gateway(qualified, nested, timer_count):
    prefix = "local:" if qualified else ""
    body = '<eventBasedGateway id="wait"/>'
    for index in range(timer_count):
        body += (
            f'<sequenceFlow id="flow_{index}" sourceRef="{prefix}wait" targetRef="{prefix}timer_{index}"/>'
            f'<intermediateCatchEvent id="timer_{index}"><timerEventDefinition>'
            "<timeDuration>'PT5M'</timeDuration></timerEventDefinition></intermediateCatchEvent>"
        )
    if nested:
        body = f'<subProcess id="sub">{body}</subProcess>'
    # A separate gateway's timer must not count toward the first gateway's limit.
    body += (
        '<eventBasedGateway id="other"/><sequenceFlow id="other_flow" sourceRef="other" targetRef="other_timer"/>'
        '<intermediateCatchEvent id="other_timer"><timerEventDefinition>'
        "<timeDuration>'PT10M'</timeDuration></timerEventDefinition></intermediateCatchEvent>"
    )
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:local="urn:test" targetNamespace="urn:test">'
        f'<process id="process">{body}</process></definitions>'
    )
    if timer_count > 1:
        with pytest.raises(ApiError, match="gateway 'wait'.*at most one timer") as error:
            _reject_unsupported_constructs(xml)
        assert error.value.error_code == "unsupported_bpmn"
        assert error.value.status_code == 400
    else:
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize(("gateway", "timer", "source", "target", "declarations", "reject"), [
    ("wait", "second", "wait", "second", "", True),
    ("wait", "second", "a:wait", "b:second", 'xmlns:a="urn:test" xmlns:b="urn:test"', True),
    ("wait", "second", "foreign:wait", "second", 'xmlns:foreign="urn:other"', False),
    ("wait", "second", "wait", "foreign:second", 'xmlns:foreign="urn:other"', False),
    ("wait", "second", "unknown:wait", "second", "", False),
    ("wait", "second", "wait", "unknown:second", "", False),
    ("wait", "second", "local:wait", "local:second", 'xmlns:local="urn:other"', False),
    ("literal:wait", "literal:second", "literal:wait", "literal:second", "", True),
])
def test_gateway_timer_limit_respects_exact_ids_and_scoped_qnames(
    gateway, timer, source, target, declarations, reject,
):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:local="urn:test" targetNamespace="urn:test">'
        '<process id="process"><subProcess id="sub">'
        f'<eventBasedGateway id="{gateway}"/>'
        f'<sequenceFlow id="first_flow" sourceRef="{gateway}" targetRef="first"/>'
        '<intermediateCatchEvent id="first"><timerEventDefinition/></intermediateCatchEvent>'
        f'<sequenceFlow id="second_flow" sourceRef="{source}" targetRef="{target}" {declarations}/>'
        f'<intermediateCatchEvent id="{timer}"><timerEventDefinition/></intermediateCatchEvent>'
        '</subProcess></process></definitions>'
    )
    if reject:
        with pytest.raises(ApiError, match="at most one timer") as error:
            _reject_unsupported_constructs(xml)
        assert error.value.error_code == "unsupported_bpmn"
        assert error.value.status_code == 400
    else:
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize(("construct", "message"), [
    ("conversation", "Conversations are not supported"),
    ("subConversation", "Conversations are not supported"),
    ("callConversation", "Conversations are not supported"),
    ("conversationLink", "Conversations are not supported"),
    ("conversationAssociation", "Conversations are not supported"),
    ("choreographyRef", "Choreographies are not supported"),
    ("choreographyTask", "Choreographies are not supported"),
    ("subChoreography", "Choreographies are not supported"),
    ("callChoreography", "Choreographies are not supported"),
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
    assert f'{construct} "node" is a modeling-only element' in error.value.message


@pytest.mark.parametrize(("root_element", "message"), [
    ('<globalConversation id="quote"/>', 'Conversations are not supported: globalConversation "quote"'),
    ('<globalChoreographyTask/>', "Choreographies are not supported: globalChoreographyTask is"),
    (
        '<choreography id="shipping"><choreographyTask id="order"/><subChoreography id="ship"/>'
        '<callChoreography id="pay"/></choreography>',
        'Choreographies are not supported: choreography "shipping"',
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



def test_catalog_ignores_unqualified_conversation_markup_in_documentation():
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:process id="process" isExecutable="true"><bpmn:documentation>'
        '<conversation>Call supplier</conversation><choreography/></bpmn:documentation>'
        '<bpmn:startEvent id="begin"/></bpmn:process></bpmn:definitions>'
    )

    _reject_unsupported_constructs(xml)


def test_catalog_lets_existing_releases_with_conversations_run():
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<bpmn:globalConversation id="talk"/><bpmn:process id="process" isExecutable="true">'
        '<bpmn:startEvent id="begin"/></bpmn:process></bpmn:definitions>'
    )

    _reject_unsupported_constructs(xml, authoring=False)
    with pytest.raises(ApiError, match="Conversations are not supported"):
        _reject_unsupported_constructs(xml)


def test_catalog_still_validates_data_stores_in_existing_releases_with_conversations():
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="test">'
        '<globalConversation id="talk"/><dataStore id="shared"/>'
        '<process id="process" isExecutable="true"><startEvent id="start"/>'
        '<dataStoreReference id="reference" dataStoreRef="shared"/></process></definitions>'
    )
    with api.data_store_provider_scope(DatabaseDataStoreProvider()):
        _reject_unsupported_constructs(xml, authoring=False)
        with pytest.raises(ApiError) as error:
            _reject_unsupported_constructs(xml)
        assert error.value.error_code == "unsupported_bpmn"

        with pytest.raises(ApiError) as error:
            _reject_unsupported_constructs(xml.replace('dataStoreRef="shared"', 'dataStoreRef="missing"'), authoring=False)
        assert error.value.error_code == "validation_error"
