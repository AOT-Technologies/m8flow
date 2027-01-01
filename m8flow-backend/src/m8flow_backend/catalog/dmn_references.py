# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""How a process model refers to a decision in the tenant DMN library.

A Business Rule Task's ``calledDecisionId`` holds ``library:<dmn>:<decision>@latest``
or ``...@3`` for a fixed version. Any other value is a decision in the model's own
DMN files.

Publishing saves the DMN documents a release uses in its contents, under
``library``, and records what "latest" meant by writing ``@latest-4`` into the
release's BPMN. So the release never reads the library again, and one reference
always means one document, even when a parent and the process it calls use
different versions. :func:`authored` turns release contents back into what the
author wrote.

No imports from the rest of the catalog, so any catalog module can use this.
"""

from __future__ import annotations

import re
from base64 import b64decode, b64encode
from typing import Any, NamedTuple

from defusedxml import ElementTree as SafeElementTree

from m8flow_backend.catalog.dmn_decisions import called_decision_ids

PREFIX = "library:"
CONTENTS_KEY = "library"
_REFERENCE = re.compile(r"library:([a-z0-9-]+):([^\s:@<>]+)@(?:(latest)(?:-(\d{1,9}))?|(\d{1,9}))")
_RELEASED_LATEST = re.compile(rb"(>\s*library:[a-z0-9-]+:[^\s:@<>]+@latest)-\d{1,9}(?=\s*<)")


class Reference(NamedTuple):
    text: str
    key: str
    decision_id: str
    latest: bool
    version: int | None  # None only for an author's "latest"

    @property
    def document(self) -> str:
        return f"{self.key}@{self.version}"

    def released(self, version: int) -> Reference:
        return self._replace(text=f"{self.text}-{version}", version=version) if self.latest else self


def parse(text: str) -> Reference | None:
    match = _REFERENCE.fullmatch(text)
    if match is None:
        return None
    key, decision_id, latest, resolved, fixed = match.groups()
    number = resolved or fixed
    return Reference(text, key, decision_id, latest is not None, int(number) if number else None)


def bpmn_files(contents: dict[str, Any]) -> dict[str, bytes]:
    """The BPMN files that mention the library at all, decoded."""
    found = {}
    for name, body in contents["files"].items():
        if name.lower().endswith(".bpmn"):
            xml = b64decode(body)
            if PREFIX.encode() in xml:
                found[name] = xml
    return found


def library_texts(xml: bytes) -> set[str]:
    called = called_decision_ids(xml.decode("utf-8", errors="replace"))
    return {text for text in called if text.startswith(PREFIX)}


def references(contents: dict[str, Any]) -> list[Reference]:
    """Every valid library reference in the contents' BPMN files."""
    texts = set().union(*map(library_texts, bpmn_files(contents).values()))
    return [reference for text in sorted(texts) if (reference := parse(text)) is not None]


def write_released(xml: bytes, reference: Reference, released: Reference) -> bytes:
    pattern = rb"(>\s*)" + re.escape(reference.text.encode()) + rb"(?=\s*<)"
    return re.sub(pattern, lambda match: match[1] + released.text.encode(), xml)


def authored(contents: dict[str, Any]) -> dict[str, Any]:
    """Release contents as the author saved them, before publishing pinned the library."""
    if CONTENTS_KEY not in contents:
        return contents
    files = dict(contents["files"])
    for name, xml in bpmn_files(contents).items():
        files[name] = b64encode(_RELEASED_LATEST.sub(rb"\1", xml)).decode("ascii")
    return {**{key: value for key, value in contents.items() if key != CONTENTS_KEY}, "files": files}


def document_for(reference: Reference, documents: dict[str, str]) -> str | None:
    """The saved document with the called decision renamed to its reference.

    m8flow-core finds a decision by the called id, and one id must always mean one
    document. ``None`` when the release has no such document or decision.
    """
    dmn_xml = documents.get(reference.document)
    if dmn_xml is None:
        return None
    root = SafeElementTree.fromstring(dmn_xml)
    for element in root:
        if element.tag.rsplit("}", 1)[-1] == "decision" and element.get("id") == reference.decision_id:
            element.set("id", reference.text)
            return SafeElementTree.tostring(root, encoding="unicode")
    return None
