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
