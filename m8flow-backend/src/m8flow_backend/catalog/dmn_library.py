# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The tenant DMN library: shared DMN files with a draft and published versions.

Callers own the transaction. Writes take the tenant's catalog lock, the same one
that publishing a process model takes.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from defusedxml import ElementTree as SafeElementTree
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from m8flow_backend import catalog
from m8flow_backend.catalog import dmn_references, versions
from m8flow_backend.catalog.dmn_decisions import decision_ids, decision_summaries, supported
from m8flow_backend.errors import ApiError
from m8flow_backend.models.dmn_library import DmnLibraryEntry, DmnLibraryVersion
from m8flow_backend.models.process_model_version import ProcessModelRelease, ProcessModelState

_KEY = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?")
# Business Rule Tasks name a decision inside a longer reference (see
# dmn_references), so an id must not contain the reference's separators.
_DECISION_ID = re.compile(r"[^\W\d][\w.-]*")


def _local_name(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _decisions(dmn_xml: str) -> list[Any]:
    try:
        root = SafeElementTree.fromstring(dmn_xml)
    except Exception as exc:  # noqa: BLE001 - any parse or entity error is bad input
        raise ApiError("invalid_file_content", "DMN XML is malformed", 400) from exc
    found = [element for element in root if _local_name(element.tag) == "decision" and element.get("id")]
    if _local_name(root.tag) != "definitions" or not found:
        raise ApiError("invalid_file_content", "DMN file must be DMN XML with a decision", 400)
    return found


def _check_publishable(dmn_xml: str) -> None:
    seen: set[str] = set()
    for element in _decisions(dmn_xml):
        decision_id = element.get("id")
        children = {_local_name(child.tag) for child in element}
        problem = None
        if not _DECISION_ID.fullmatch(decision_id):
            problem = "has an id with characters that are not allowed"
        elif decision_id in seen:
            problem = "is defined more than once"
        elif "informationRequirement" in children:  # m8flow-core refuses these too
            problem = "depends on other decisions, which is not supported"
        elif "decisionTable" not in children:
            problem = "is not a decision table; only decision tables are supported"
        if problem:
            raise ApiError("invalid_dmn", f"This DMN cannot be published: decision '{decision_id}' {problem}.", 422)
        seen.add(decision_id)


def summaries(session: Session, tenant_id: str | None) -> list[dict[str, Any]]:
    """Live entries of one tenant, or of every tenant for ``None`` (super-admin reads)."""
    latest = DmnLibraryVersion
    query = (
        select(DmnLibraryEntry, latest.dmn_xml)
        .outerjoin(latest, and_(
            latest.m8f_tenant_id == DmnLibraryEntry.m8f_tenant_id,
            latest.key == DmnLibraryEntry.key,
            latest.version == DmnLibraryEntry.latest_version,
        ))
        .where(DmnLibraryEntry.deleted.is_(False))
        .order_by(DmnLibraryEntry.m8f_tenant_id, DmnLibraryEntry.key)
    )
    if tenant_id is not None:
        query = query.where(DmnLibraryEntry.m8f_tenant_id == tenant_id)
    return [_summary(entry, published_xml) for entry, published_xml in session.execute(query)]


def get(session: Session, tenant_id: str, key: str) -> DmnLibraryEntry:
    entry = session.get(DmnLibraryEntry, (tenant_id, key), populate_existing=True)
    if entry is None or entry.deleted:
        raise ApiError("not_found", "DMN not found in the library", 404)
    return entry


def version(session: Session, entry: DmnLibraryEntry, number: int | None) -> DmnLibraryVersion | None:
    if number is None:
        return None
    return session.get(DmnLibraryVersion, (entry.m8f_tenant_id, entry.key, number))


def get_version(session: Session, entry: DmnLibraryEntry, number: int) -> DmnLibraryVersion:
    found = version(session, entry, number)
    if found is None:
        raise ApiError("not_found", f"Version {number} of this DMN was not found", 404)
    return found


def for_write(session: Session, tenant_id: str, key: str, *, expected: str | None) -> DmnLibraryEntry:
    versions.lock_tenant(session, tenant_id)
    entry = get(session, tenant_id, key)
    if expected is not None and expected != entry.working_revision:
        raise ApiError("stale_working_revision", "The draft changed. Reload the DMN before trying again.", 409)
    return entry


def _touch(entry: DmnLibraryEntry) -> None:
    entry.working_revision = uuid4().hex
    entry.updated_at = datetime.now(UTC)


def create(
    session: Session, tenant_id: str, key: str, *, display_name: str = "", description: str = "",
    dmn_xml: str | None = None,
) -> DmnLibraryEntry:
    if not _KEY.fullmatch(key):
        raise ApiError(
            "invalid_dmn_key", "Use 1 to 100 lowercase letters, digits and hyphens, without a hyphen at either end.", 400,
        )
    if dmn_xml is None:
        dmn_xml = catalog.default_dmn_xml(decision_id=f"Decision_{key.replace('-', '_')}")
    _decisions(dmn_xml)
    versions.lock_tenant(session, tenant_id)
    entry = session.get(DmnLibraryEntry, (tenant_id, key), populate_existing=True)
    if entry is not None and not entry.deleted:
        raise ApiError("dmn_exists", "A DMN with this key already exists in the library", 409)
    if entry is None:
        entry = DmnLibraryEntry(m8f_tenant_id=tenant_id, key=key)
        session.add(entry)
    entry.display_name = display_name.strip() or key
    entry.description = description.strip()
    entry.working_xml = dmn_xml
    entry.latest_version = None  # a reused key offers nothing until its own first publish
    entry.deleted = False
    _touch(entry)
    session.flush()
    return entry


def update(
    entry: DmnLibraryEntry, *, display_name: str | None = None, description: str | None = None,
    dmn_xml: str | None = None,
) -> None:
    if dmn_xml is not None:
        _decisions(dmn_xml)
        entry.working_xml = dmn_xml
    if display_name is not None:
        entry.display_name = display_name.strip() or entry.key
    if description is not None:
        entry.description = description.strip()
    _touch(entry)


def publish(session: Session, entry: DmnLibraryEntry, *, username: str) -> None:
    """Save the draft as a new version. An unchanged draft keeps the current one."""
    _check_publishable(entry.working_xml)
    latest = version(session, entry, entry.latest_version)
    if latest is not None and latest.dmn_xml == entry.working_xml:
        return
    # Not `latest_version`: a deleted DMN with this key may have left versions.
    number = (session.scalar(select(func.max(DmnLibraryVersion.version)).where(
        DmnLibraryVersion.m8f_tenant_id == entry.m8f_tenant_id, DmnLibraryVersion.key == entry.key,
    )) or 0) + 1
    session.add(DmnLibraryVersion(
        m8f_tenant_id=entry.m8f_tenant_id, key=entry.key, version=number, dmn_xml=entry.working_xml,
        published_at=datetime.now(UTC), published_by=username,
    ))
    entry.latest_version = number
    _touch(entry)
    session.flush()


def restore(session: Session, entry: DmnLibraryEntry, number: int) -> None:
    entry.working_xml = get_version(session, entry, number).dmn_xml
    _touch(entry)


def usage(session: Session, tenant_id: str, key: str) -> list[dict[str, Any]]:
    """Process models whose draft or current release calls a decision of this DMN.

    Older releases don't count: each one keeps its own copy of the document.
    """
    # ponytail: reads every model in the tenant; add an index table if libraries get slow.
    query = (
        select(ProcessModelState, ProcessModelRelease)
        .outerjoin(ProcessModelRelease, and_(
            ProcessModelRelease.m8f_tenant_id == ProcessModelState.m8f_tenant_id,
            ProcessModelRelease.model_id == ProcessModelState.model_id,
            ProcessModelRelease.version == ProcessModelState.latest_version,
        ))
        .where(ProcessModelState.m8f_tenant_id == tenant_id, ProcessModelState.deleted.is_(False))
        .order_by(ProcessModelState.model_id)
    )
    found = []
    for model, latest in session.execute(query):
        draft = [ref for ref in dmn_references.references(model.working) if ref.key == key]
        released = [] if latest is None else [ref for ref in dmn_references.references(latest.contents) if ref.key == key]
        if draft or released:
            found.append({
                "process_model_id": model.model_id,
                "display_name": model.display_name,
                "draft_versions": sorted({"latest" if ref.latest else str(ref.version) for ref in draft}),
                "published_versions": sorted({ref.version for ref in released if ref.version is not None}),
            })
    return found


def delete(session: Session, entry: DmnLibraryEntry) -> None:
    """Hide the entry. Its versions stay, so reusing the key continues their numbers."""
    used_by = usage(session, entry.m8f_tenant_id, entry.key)
    if used_by:
        names = ", ".join(row["display_name"] for row in used_by[:5])
        more = f" and {len(used_by) - 5} more" if len(used_by) > 5 else ""
        raise ApiError("dmn_in_use", f"This DMN can't be deleted because these process models use it: {names}{more}.", 409)
    entry.deleted = True
    _touch(entry)


def _resolve(session: Session, tenant_id: str, text: str) -> tuple[dmn_references.Reference, str]:
    """The released form of a library reference in a draft, and the document it means now."""
    def fail(reason: str) -> ApiError:
        return ApiError("invalid_process_model", f"This process model cannot be published: {reason}", 422)

    reference = dmn_references.parse(text)
    if reference is None or (reference.latest and reference.version is not None):
        raise fail(f"'{text}' is not a valid library decision reference.")
    entry = session.get(DmnLibraryEntry, (tenant_id, reference.key))
    if entry is None or entry.deleted:
        raise fail(f"the DMN '{reference.key}' is not in the library.")
    number = entry.latest_version if reference.latest else reference.version
    if number is None:
        raise fail(f"the DMN '{reference.key}' has no published version.")
    found = version(session, entry, number)
    if found is None:
        raise fail(f"the DMN '{reference.key}' has no version {number}.")
    if reference.decision_id not in decision_ids(found.dmn_xml):
        raise fail(f"version {number} of the DMN '{reference.key}' has no decision '{reference.decision_id}'.")
    return reference.released(number), found.dmn_xml


def release_contents(session: Session, model: ProcessModelState) -> dict[str, Any]:
    """What a release of the model's draft stores: the draft and the library documents it uses."""
    files = dict(model.working["files"])
    documents: dict[str, str] = {}
    for name, xml in dmn_references.bpmn_files(model.working).items():
        expected = set()
        for text in sorted(dmn_references.library_texts(xml)):
            released, dmn_xml = _resolve(session, model.m8f_tenant_id, text)
            reference = dmn_references.parse(text)
            documents[released.document] = dmn_xml
            expected.add(released.text)
            xml = dmn_references.write_released(xml, reference, released)
        if dmn_references.library_texts(xml) != expected:
            raise ApiError(
                "invalid_process_model",
                f"This process model cannot be published: {name} writes a library decision in an unsupported form.", 422,
            )
        files[name] = versions.encode_file(xml)
    if not documents:
        return model.working
    if not supported():
        raise ApiError("invalid_process_model", "The installed m8flow-core does not support library decisions.", 422)
    return {**model.working, "files": files, dmn_references.CONTENTS_KEY: documents}


def _summary(entry: DmnLibraryEntry, published_xml: str | None) -> dict[str, Any]:
    return {
        "key": entry.key,
        "tenant_id": entry.m8f_tenant_id,
        "display_name": entry.display_name,
        "description": entry.description,
        "latest_version": entry.latest_version,
        "has_unpublished_changes": published_xml != entry.working_xml,
        "working_revision": entry.working_revision,
        "updated_at": entry.updated_at.isoformat(),
        # What a Business Rule Task can choose: the decisions of the latest version.
        "published_decisions": decision_summaries(published_xml) if published_xml else [],
    }


def detail(session: Session, entry: DmnLibraryEntry) -> dict[str, Any]:
    history = session.execute(
        select(DmnLibraryVersion.version, DmnLibraryVersion.published_at, DmnLibraryVersion.published_by)
        .where(DmnLibraryVersion.m8f_tenant_id == entry.m8f_tenant_id, DmnLibraryVersion.key == entry.key)
        .order_by(DmnLibraryVersion.version.desc())
    )
    latest = version(session, entry, entry.latest_version)
    return {
        **_summary(entry, latest.dmn_xml if latest is not None else None),
        "dmn_xml": entry.working_xml,
        "decisions": decision_summaries(entry.working_xml),
        "versions": [
            {"version": number, "published_at": at.isoformat(), "published_by": by} for number, at, by in history
        ],
    }


def version_detail(found: DmnLibraryVersion) -> dict[str, Any]:
    return {
        "version": found.version,
        "published_at": found.published_at.isoformat(),
        "published_by": found.published_by,
        "dmn_xml": found.dmn_xml,
        "decisions": decision_summaries(found.dmn_xml),
    }
