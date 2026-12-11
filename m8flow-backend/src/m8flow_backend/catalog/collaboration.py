# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from typing import TypedDict

from lxml import etree

from m8flow_backend.errors import ApiError

BPMN = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
MESSAGE_EVENT_PARENTS = {
    BPMN + name
    for name in (
        "startEvent",
        "intermediateCatchEvent",
        "intermediateThrowEvent",
        "endEvent",
        "boundaryEvent",
    )
}


def is_bpmn_event_definition(tag: object) -> bool:
    return (
        isinstance(tag, str)
        and tag.startswith(BPMN)
        and tag.endswith(("EventDefinition", "}eventDefinitionRef"))
    )


class CollaborationParticipant(TypedDict):
    id: str
    name: str
    startable: bool


def start_conditions(source: str) -> list[str] | None:
    """Condition expressions when every start event of the executable processes is
    conditional only, else None. Collaborations with two or more executable pools
    return None: they start through the participant picker. A single pool takes
    the ordinary start path, so its conditions are returned."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        root = etree.fromstring(source.encode("utf-8"), parser)
    except etree.XMLSyntaxError:
        return None
    if root.find(BPMN + "collaboration") is not None and collaboration_participants(source) is not None:
        return None
    starts = [
        event
        for process in root.findall(BPMN + "process")
        if process.get("isExecutable") in {"true", "1"}
        for event in process.findall(BPMN + "startEvent")
    ]
    conditions = []
    for event in starts:
        definitions = [child for child in event if is_bpmn_event_definition(child.tag)]
        if len(definitions) != 1 or definitions[0].tag != BPMN + "conditionalEventDefinition":
            return None
        conditions.append(definitions[0].findtext(BPMN + "condition", "").strip())
    return conditions or None


def collaboration_participants(
    source: str, *, strict: bool = False
) -> list[CollaborationParticipant] | None:
    """Preview executable participants; strict Start validation rejects invalid models.

    Valid models with fewer than two executable participants retain the ordinary
    single-process start path. Preview callers omit invalid collaboration data.
    """
    def invalid(message: str) -> None:
        if strict:
            raise ApiError("invalid_process_model", message, 400)
        return None

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        root = etree.fromstring(source.encode("utf-8"), parser)
    except etree.XMLSyntaxError:
        return invalid("The primary BPMN contains malformed XML.")
    if root.getroottree().docinfo.doctype:
        return invalid("DOCTYPE declarations are not supported in BPMN models.")
    collaborations = root.findall(BPMN + "collaboration")
    if not collaborations:
        return None
    if len(collaborations) != 1:
        return invalid("The primary BPMN must contain at most one collaboration.")
    processes = {
        node.get("id"): node
        for node in root.findall(BPMN + "process")
        if node.get("id")
    }
    namespace = root.get("targetNamespace")
    seen_process_ids: set[str] = set()
    participants: list[CollaborationParticipant] = []
    for participant in collaborations[0].findall(BPMN + "participant"):
        process_id = participant.get("processRef")
        if process_id is None:
            continue  # Black-box pool.
        if ":" in process_id:
            prefix, process_id = process_id.split(":", 1)
            # Core resolves qualified references only within this document.
            if namespace is None or participant.nsmap.get(prefix) != namespace:
                return invalid("Collaboration participant processRef must resolve within this BPMN document.")
        process = processes.get(process_id)
        if process is None:
            return invalid("Collaboration participant processRef references a missing process.")
        if process_id in seen_process_ids:
            return invalid("Collaboration participants must reference distinct processes.")
        seen_process_ids.add(process_id)
        if process.get("isExecutable") not in {"true", "1"}:
            continue
        participants.append(
            {
                "id": process_id,
                "name": participant.get("name") or process.get("name") or process_id,
                "startable": any(
                    not any(is_bpmn_event_definition(child.tag) for child in event)
                    for event in process.findall(BPMN + "startEvent")
                ),
            }
        )
    return participants if len(participants) >= 2 else None
