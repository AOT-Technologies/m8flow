# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

from m8flow_backend.catalog import _reject_unsupported_constructs
from m8flow_backend.catalog.collaboration import collaboration_participants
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
    with pytest.raises(ApiError, match=f"Unsupported BPMN construct: {element}") as error:
        _reject_unsupported_constructs(xml)
    assert error.value.status_code == 400


@pytest.mark.parametrize("element", ["correlationKey", "correlationProperty", "correlationSubscription"])
def test_ordinary_model_without_messages_rejects_correlation_metadata(element):
    xml = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<{element} id="unsupported"/><process id="plain" isExecutable="true"/>'
        '</definitions>'
    )
    with pytest.raises(ApiError, match=f"Unsupported BPMN construct: {element}"):
        _reject_unsupported_constructs(xml)


def test_external_correlation_model_still_validates():
    xml = (Path(__file__).resolve().parents[2] / "fixtures/message_waiting.bpmn").read_text(encoding="utf-8")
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
        """<bpmn:boundaryEvent id="Boundary" attachedToRef="ApproveOrder">
          <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
        </bpmn:boundaryEvent>""",
        """<bpmn:intermediateCatchEvent id="Mixed">
          <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
          <bpmn:timerEventDefinition><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition>
        </bpmn:intermediateCatchEvent>""",
        """<bpmn:subProcess id="EventSubprocess" triggeredByEvent="true">
          <bpmn:startEvent id="EventStart" isInterrupting="false">
            <bpmn:messageEventDefinition messageRef="ConfirmOrder"/>
          </bpmn:startEvent>
        </bpmn:subProcess>""",
    ],
    ids=["nested", "boundary", "multiple-definitions", "event-subprocess"],
)
def test_message_filter_rejects_unsupported_message_contexts(collaboration_xml, event):
    start = '<bpmn:startEvent id="OrderStart"/>'
    xml = collaboration_xml.replace(start, f"{start}{event}")
    with pytest.raises(ApiError) as error:
        _reject_unsupported_constructs(xml)
    assert error.value.error_code == "unsupported_bpmn"
