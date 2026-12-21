# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

from m8flow_backend import catalog
from m8flow_backend.catalog import _reject_unsupported_constructs
from m8flow_backend.catalog.collaboration import collaboration_participants, start_conditions
from m8flow_backend.errors import ApiError


@pytest.fixture
def collaboration_xml():
    return (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "order-fulfilment-collaboration.bpmn"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "namespace_scope", ["OrderDefinitions", "OrderCollaboration", "OrderPool"]
)
@pytest.mark.parametrize("strict", [False, True])
def test_preview_keeps_local_qnames_and_unprefixed_ids_in_pool_order(
    collaboration_xml, namespace_scope, strict
):
    xml = collaboration_xml.replace(
        'processRef="orders:Order"', 'processRef="local:Order"'
    ).replace(
        f'id="{namespace_scope}"',
        f'id="{namespace_scope}" xmlns:local="urn:m8flow:orders"',
        1,
    )
    assert collaboration_participants(xml, strict=strict) == [
        {"id": "Order", "name": "Order", "startable": True},
        {"id": "Fulfilment", "name": "Fulfilment", "startable": True},
    ]


@pytest.mark.parametrize(
    "process_ref", ["foreign:Order", "unbound:Order", "Missing", "Order"]
)
def test_preview_rejects_invalid_process_refs_even_with_two_valid_pools(
    collaboration_xml, process_ref
):
    xml = collaboration_xml.replace(
        'id="ExternalPool" name="External"',
        f'id="ExternalPool" name="External" xmlns:foreign="urn:foreign" processRef="{process_ref}"',
    )
    assert collaboration_participants(xml) is None
    with pytest.raises(ApiError) as error:
        collaboration_participants(xml, strict=True)
    assert error.value.error_code == "invalid_process_model"
    assert error.value.status_code == 400


def test_preview_requires_two_executable_participants(collaboration_xml):
    xml = collaboration_xml.replace(
        'id="Fulfilment" isExecutable="true"', 'id="Fulfilment" isExecutable="false"'
    )
    assert collaboration_participants(xml) is None
    assert collaboration_participants(xml, strict=True) is None


@pytest.mark.parametrize("fixture", ["invoice_approval_poc.bpmn", "submitters_lane.bpmn"])
def test_strict_validation_preserves_ordinary_and_single_pool_models(fixture):
    xml = (Path(__file__).resolve().parents[2] / "fixtures" / fixture).read_text(encoding="utf-8")
    assert collaboration_participants(xml, strict=True) is None


def test_preview_rejects_doctype(collaboration_xml):
    xml = collaboration_xml.replace("<!-- SPDX", "<!DOCTYPE definitions>\n<!-- SPDX", 1)
    assert collaboration_participants(xml) is None
    with pytest.raises(ApiError, match="DOCTYPE"):
        collaboration_participants(xml, strict=True)


def test_preview_rejects_malformed_xml(collaboration_xml):
    assert (
        collaboration_participants(
            collaboration_xml.removesuffix("</bpmn:definitions>\n")
        )
        is None
    )
    with pytest.raises(ApiError, match="malformed XML"):
        collaboration_participants(
            collaboration_xml.removesuffix("</bpmn:definitions>\n"), strict=True
        )


def test_strict_validation_rejects_multiple_collaborations(collaboration_xml):
    xml = collaboration_xml.replace(
        "</bpmn:collaboration>", '</bpmn:collaboration><bpmn:collaboration id="Other"/>'
    )
    assert collaboration_participants(xml) is None
    with pytest.raises(ApiError, match="at most one collaboration"):
        collaboration_participants(xml, strict=True)


def test_message_filter_accepts_supported_collaboration(collaboration_xml):
    _reject_unsupported_constructs(collaboration_xml)


@pytest.mark.parametrize("element", ["correlationKey", "correlationProperty", "correlationSubscription"])
@pytest.mark.parametrize("has_messages", [True, False])
def test_collaboration_rejects_unvalidated_correlation_metadata(collaboration_xml, element, has_messages):
    xml = collaboration_xml.replace("</bpmn:definitions>", f'<bpmn:{element} id="unsupported"/></bpmn:definitions>')
    if not has_messages:
        from xml.etree import ElementTree

        root = ElementTree.fromstring(xml)
        for parent in root.iter():
            for child in list(parent):
                if child.tag.endswith("}messageEventDefinition"):
                    parent.remove(child)
        xml = ElementTree.tostring(root, encoding="unicode")
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
    assert error.value.status_code == 400


@pytest.mark.parametrize("element", ["correlationKey", "correlationProperty", "correlationSubscription"])
def test_ordinary_model_without_messages_rejects_correlation_metadata(element):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<{element} id="unsupported"/><process id="plain" isExecutable="true"/>'
        '</definitions>'
    )
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"


def test_external_correlation_model_still_validates():
    xml = (Path(__file__).resolve().parents[2] / "fixtures/message_waiting.bpmn").read_text(encoding="utf-8")
    _reject_unsupported_constructs(xml)


def test_collaboration_accepts_validated_correlation_and_python_expressions():
    xml = (Path(__file__).resolve().parents[2] / "fixtures/correlated-collaboration.bpmn").read_text(encoding="utf-8")
    _reject_unsupported_constructs(xml)
    with pytest.raises(ApiError, match="Invalid Python correlation expression"):
        _reject_unsupported_constructs(xml.replace("order['id']", "order["))


def test_collaboration_correlation_stays_rejected_on_an_older_core(monkeypatch):
    monkeypatch.setattr(catalog.api, "CorrelateMessageCommand", type("OldCommand", (), {}))
    xml = (Path(__file__).resolve().parents[2] / "fixtures/correlated-collaboration.bpmn").read_text(encoding="utf-8")
    with pytest.raises(ApiError, match="Unsupported BPMN construct: correlationProperty"):
        _reject_unsupported_constructs(xml)


@pytest.mark.parametrize("name", ["malformed", "message-event", "compensation-event"])
def test_refused_e2e_fixtures_are_rejected_before_storage(name):
    source = Path(__file__).resolve().parents[4] / "m8flow-designer/e2e/seed/catalog/refused" / f"{name}.bpmn"
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(source.read_text(encoding="utf-8"))
    assert error.value.status_code == 400


@pytest.mark.parametrize("process_id", [None, "Order"])
def test_versioned_collaboration_defers_participant_selection_until_start(collaboration_xml, process_id):
    from m8flow_backend.catalog import versioned, versions

    contents = versions.snapshot({"orders.bpmn": collaboration_xml.encode()}, "orders.bpmn", process_id)
    assert versioned.selected_process_id(contents, "orders", validate_start=True) is None


@pytest.mark.parametrize(
    "event",
    [
        """<bpmn:subProcess id="Nested">
          <bpmn:intermediateCatchEvent id="NestedCatch">
            <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
          </bpmn:intermediateCatchEvent>
        </bpmn:subProcess>""",
        """<bpmn:intermediateCatchEvent id="Mixed">
          <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
          <bpmn:timerEventDefinition><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition>
        </bpmn:intermediateCatchEvent>""",
        """<bpmn:subProcess id="Nested">
          <bpmn:subProcess id="NestedEventSubprocess" triggeredByEvent="true">
            <bpmn:startEvent id="NestedEventStart">
              <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
            </bpmn:startEvent>
          </bpmn:subProcess>
        </bpmn:subProcess>""",
    ],
    ids=["nested", "multiple-definitions", "nested-event-subprocess"],
)
@pytest.mark.parametrize("core_supports", [True, False], ids=["core-delivers", "core-1.1.0b3"])
def test_message_filter_rejects_unsupported_message_contexts(collaboration_xml, event, core_supports, monkeypatch):
    monkeypatch.setattr(catalog, "_core_delivers_boundary_and_event_subprocess_messages", lambda: core_supports)
    start = '<bpmn:startEvent id="OrderStart"/>'
    xml = collaboration_xml.replace(start, f"{start}{event}")
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
    if core_supports:
        # Only top-level catches are Message Flow targets; the scan rejects the nested one.
        assert error.value.message == "Unsupported BPMN construct: messageEventDefinition"


@pytest.mark.parametrize("interrupting", ["true", "false"])
@pytest.mark.parametrize(
    "event",
    [
        """<bpmn:boundaryEvent id="Boundary" attachedToRef="ApproveOrder" cancelActivity="{interrupting}">
          <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
        </bpmn:boundaryEvent>""",
        """<bpmn:subProcess id="EventSubprocess" triggeredByEvent="true">
          <bpmn:startEvent id="EventStart" isInterrupting="{interrupting}">
            <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
          </bpmn:startEvent>
        </bpmn:subProcess>""",
    ],
    ids=["boundary", "event-subprocess"],
)
@pytest.mark.parametrize("core_supports", [True, False], ids=["core-delivers", "core-1.1.0b3"])
def test_message_filter_accepts_boundary_and_event_subprocess_catches_when_core_delivers(
    collaboration_xml, event, interrupting, core_supports, monkeypatch
):
    """Older cores parse these catches but never route a message to them, so they stay rejected."""
    monkeypatch.setattr(catalog, "_core_delivers_boundary_and_event_subprocess_messages", lambda: core_supports)
    start = '<bpmn:startEvent id="OrderStart"/>'
    xml = collaboration_xml.replace(start, f"{start}{event.format(interrupting=interrupting)}")
    if core_supports:
        _reject_unsupported_constructs(xml)
    else:
        with pytest.raises(ApiError) as error:
            _reject_unsupported_constructs(xml)
        assert error.value.error_code == "unsupported_bpmn"


requires_core_delivery = pytest.mark.skipif(
    not catalog._core_delivers_boundary_and_event_subprocess_messages(),
    reason="installed m8flow-core validates only inline message catches",
)
CORRELATED_CATCH = """<intermediateCatchEvent id="payment_catch">
      <messageEventDefinition messageRef="tns:payment_message"/>
    </intermediateCatchEvent>"""


NEW_CATCHES = pytest.mark.parametrize(
    "catch",
    [
        '<userTask id="work"/><boundaryEvent id="payment_catch" attachedToRef="work" '
        'cancelActivity="{interrupting}"><messageEventDefinition messageRef="tns:payment_message"/>'
        "</boundaryEvent>",
        '<subProcess id="handler" triggeredByEvent="true"><startEvent id="payment_catch" '
        'isInterrupting="{interrupting}"><messageEventDefinition messageRef="tns:payment_message"/>'
        "</startEvent></subProcess>",
    ],
    ids=["boundary", "event-subprocess"],
)


@requires_core_delivery
@pytest.mark.parametrize("interrupting", ["true", "false"])
@NEW_CATCHES
def test_external_correlation_accepts_boundary_and_event_subprocess_catches(catch, interrupting):
    xml = (Path(__file__).resolve().parents[2] / "fixtures/message_waiting.bpmn").read_text(encoding="utf-8")
    _reject_unsupported_constructs(xml.replace(CORRELATED_CATCH, catch.format(interrupting=interrupting)))


@pytest.mark.parametrize("validator_accepts", [True, False], ids=["permissive-validator", "core-validator"])
@NEW_CATCHES
def test_external_correlation_rejects_boundary_and_event_subprocess_catches_on_older_core(
    catch, validator_accepts, monkeypatch
):
    """Core 1.1.0b3 parses these catches but never delivers to them, so they would wait forever."""
    monkeypatch.setattr(catalog, "_core_delivers_boundary_and_event_subprocess_messages", lambda: False)
    if validator_accepts:
        monkeypatch.setattr(catalog.api, "validate_message_bpmn", lambda xml: None)
    xml = (Path(__file__).resolve().parents[2] / "fixtures/message_waiting.bpmn").read_text(encoding="utf-8")
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml.replace(CORRELATED_CATCH, catch.format(interrupting="true")))
    assert error.value.error_code == "unsupported_bpmn"
    # The intermediate catch stays supported on that core.
    _reject_unsupported_constructs(xml)


@requires_core_delivery
def test_external_correlation_rejects_event_subprocess_catch_without_correlation():
    xml = (Path(__file__).resolve().parents[2] / "fixtures/message_waiting.bpmn").read_text(encoding="utf-8")
    xml = xml.replace(
        CORRELATED_CATCH,
        '<subProcess id="handler" triggeredByEvent="true"><startEvent id="payment_catch">'
        '<messageEventDefinition messageRef="tns:payment_message"/></startEvent></subProcess>',
    )
    xml = xml[: xml.index("    <correlationSubscription")] + "  </process>\n</definitions>"
    with pytest.raises(ApiError, match="correlation key") as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"


def test_conditional_only_pool_in_two_pool_collaboration_is_not_startable(collaboration_xml):
    """Out of scope: two-pool collaborations cannot collect start data, so a
    conditional-only participant stays disabled and gets no start dialog."""
    xml = collaboration_xml.replace(
        '<bpmn:startEvent id="OrderStart"/>',
        '<bpmn:startEvent id="OrderStart"><bpmn:conditionalEventDefinition>'
        '<bpmn:condition xsi:type="bpmn:tFormalExpression" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">stock_level &lt; 10</bpmn:condition>'
        "</bpmn:conditionalEventDefinition></bpmn:startEvent>",
    )
    assert collaboration_participants(xml) == [
        {"id": "Order", "name": "Order", "startable": False},
        {"id": "Fulfilment", "name": "Fulfilment", "startable": True},
    ]
    assert start_conditions(xml) is None
