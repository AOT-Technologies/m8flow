# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

from xml.etree import ElementTree

from m8flow_backend.services.template_service import TemplateService


def test_template_process_id_remap_updates_internal_call_activity_reference():
    source = b"""<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\">
      <bpmn:process id=\"parent\"><bpmn:callActivity id=\"call\" calledElement=\"child\" /></bpmn:process>
      <bpmn:process id=\"child\" />
      <bpmndi:BPMNDiagram xmlns:bpmndi=\"http://www.omg.org/spec/BPMN/20100524/DI\"><bpmndi:BPMNPlane bpmnElement=\"child\" /></bpmndi:BPMNDiagram>
    </bpmn:definitions>"""

    transformed, primary_process_id = TemplateService._transform_bpmn_content(
        source, "imported-model"
    )

    root = ElementTree.fromstring(transformed)
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    process_ids = [node.get("id") for node in root.findall("bpmn:process", ns)]
    call = root.find(".//bpmn:callActivity", ns)

    assert primary_process_id == process_ids[0]
    assert len(process_ids) == 2
    assert process_ids[0] != "parent"
    assert process_ids[1] != "child"
    assert call is not None
    assert call.get("calledElement") == process_ids[1]
    diagram_plane = root.find(".//{http://www.omg.org/spec/BPMN/20100524/DI}BPMNPlane")
    assert diagram_plane is not None
    assert diagram_plane.get("bpmnElement") == process_ids[1]


def test_template_process_id_remap_preserves_external_call_activity_reference():
    source = b"""<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\">
      <bpmn:process id=\"parent\"><bpmn:callActivity id=\"call\" calledElement=\"external-child\" /></bpmn:process>
    </bpmn:definitions>"""

    transformed, _ = TemplateService._transform_bpmn_content(source, "imported-model")

    root = ElementTree.fromstring(transformed)
    call = root.find(".//{http://www.omg.org/spec/BPMN/20100524/MODEL}callActivity")
    assert call is not None
    assert call.get("calledElement") == "external-child"


def test_template_process_id_remap_preserves_prefix_on_internal_qname_reference():
    source = b"""<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\"
      targetNamespace=\"http://m8flow.test/processes\"
      xmlns:tns=\"http://m8flow.test/processes\">
      <bpmn:process id=\"parent\">
        <bpmn:callActivity id=\"internal-call\" calledElement='tns:child' />
        <bpmn:callActivity id=\"external-call\" calledElement=\"tns:external-child\" />
      </bpmn:process>
      <bpmn:process id=\"child\" />
    </bpmn:definitions>"""

    transformed, _ = TemplateService._transform_bpmn_content(source, "imported-model")

    root = ElementTree.fromstring(transformed)
    ns = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL"}
    process_ids = [node.get("id") for node in root.findall("bpmn:process", ns)]
    calls = {
        node.get("id"): node
        for node in root.findall(".//bpmn:callActivity", ns)
    }

    assert calls["internal-call"].get("calledElement") == f"tns:{process_ids[1]}"
    assert calls["external-call"].get("calledElement") == "tns:external-child"


def test_template_process_id_remap_does_not_rewrite_external_namespace_collision():
    source = b"""<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\"
      targetNamespace=\"http://m8flow.test/processes\"
      xmlns:tns=\"http://external.test/processes\">
      <bpmn:process id=\"parent\">
        <bpmn:callActivity id=\"external-call\" calledElement=\"tns:child\" />
      </bpmn:process>
      <bpmn:process id=\"child\" />
    </bpmn:definitions>"""

    transformed, _ = TemplateService._transform_bpmn_content(source, "imported-model")

    root = ElementTree.fromstring(transformed)
    call = root.find(".//{http://www.omg.org/spec/BPMN/20100524/MODEL}callActivity")
    assert call is not None
    assert call.get("calledElement") == "tns:child"
