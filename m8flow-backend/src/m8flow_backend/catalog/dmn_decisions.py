# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Read the decisions a DMN document defines and the ones a BPMN document calls.

No host imports, so catalog modules can list decisions
without importing :mod:`m8flow_backend.catalog.decisions`, which imports them.
"""

from __future__ import annotations

from typing import Any

from defusedxml import ElementTree as SafeElementTree
from m8flow_core import api


def supported() -> bool:
    """Whether the installed m8flow-core accepts decision sources."""
    return hasattr(api, "set_default_decision_source_resolver") and hasattr(
        api, "DecisionSource"
    )


def _local_name(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _decisions(dmn_xml: str) -> list[Any]:
    try:
        root = SafeElementTree.fromstring(dmn_xml)
    except Exception:  # noqa: BLE001 - malformed DMN simply has no decisions
        return []
    return [
        element
        for element in root
        if _local_name(element.tag) == "decision" and element.get("id")
    ]


def decision_ids(dmn_xml: str) -> list[str]:
    """Ids of every decision in a DMN document, in document order."""
    return [element.get("id") for element in _decisions(dmn_xml)]


def decision_summaries(dmn_xml: str) -> list[dict[str, str]]:
    """``[{"id", "name"}]`` for every decision in a DMN document, for file listings."""
    return [
        {"id": element.get("id"), "name": element.get("name") or element.get("id")}
        for element in _decisions(dmn_xml)
    ]


def called_decision_ids(bpmn_xml: str) -> set[str]:
    """Decisions the BPMN's business rule tasks call: `spiffworkflow:calledDecisionId`,
    the reference core's Spiff parser resolves."""
    try:
        root = SafeElementTree.fromstring(bpmn_xml)
    except (SafeElementTree.ParseError, ValueError):
        return set()
    return {(el.text or "").strip() for el in root.iter() if _local_name(el.tag) == "calledDecisionId"}


__all__ = ["called_decision_ids", "decision_ids", "decision_summaries"]
