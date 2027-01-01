# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from urllib.parse import unquote
from xml.etree.ElementTree import Element, ParseError

from typing import Any

from defusedxml import ElementTree as SafeElementTree
from sqlalchemy.orm import Session

from m8flow_core import api
from m8flow_core.errors import ValidationError

from m8flow_backend.errors import ApiError
from m8flow_backend.catalog.collaboration import (
    BPMN,
    MESSAGE_EVENT_PARENTS,
    CollaborationParticipant,
    collaboration_participants,
    is_bpmn_event_definition,
    start_conditions,
)
from m8flow_backend.observability.log_sanitize import sanitize_log_value
from m8flow_backend import workflow
from m8flow_backend.catalog import versioned, versions

LOGGER = logging.getLogger(__name__)

UNSUPPORTED_CONSTRUCTS = ("compensateEventDefinition",)

# Modeling-only BPMN views (spec 9.4, chapter 11) that no executable process runs:
# element name -> (category, what to do instead).
_CONVERSATION = ("Conversations", "Remove it; put correlation keys directly on the collaboration.")
_CHOREOGRAPHY = ("Choreographies", "Remove it and model each participant's process instead.")
_MODELING_ONLY_CONSTRUCTS = {
    **dict.fromkeys((
        "conversation", "subConversation", "callConversation", "globalConversation",
        "conversationLink", "conversationAssociation",
    ), _CONVERSATION),
    **dict.fromkeys((
        "choreography", "choreographyRef", "choreographyTask", "subChoreography",
        "callChoreography", "globalChoreographyTask",
    ), _CHOREOGRAPHY),
}

_GROUP_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_BPMN_DATA_REFERENCE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
# Error contract for a path that would leave the tenant root: same codes the routes used before
# the shared guard (invalid_process_group / invalid_process_model), chosen per call site.
_GROUP_PATH_ERROR = {"error_code": "invalid_process_group", "message": "Invalid process group identifier"}
_MODEL_PATH_ERROR = {"error_code": "invalid_process_model", "message": "Invalid process model identifier"}

# Startable seed diagram for a newly created process model. `{process_id}` is
# replaced with an NCName derived from the model leaf. StartEvent_1 is the
# start the designer can open in the modeler.
_DEFAULT_BPMN_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" xmlns:di="http://www.omg.org/spec/DD/20100524/DI" id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="{process_id}" isExecutable="true">
    <bpmn:startEvent id="StartEvent_1">
      <bpmn:outgoing>Flow_1</bpmn:outgoing>
    </bpmn:startEvent>
    <bpmn:manualTask id="Activity_1" name="Task">
      <bpmn:incoming>Flow_1</bpmn:incoming>
      <bpmn:outgoing>Flow_2</bpmn:outgoing>
    </bpmn:manualTask>
    <bpmn:endEvent id="EndEvent_1">
      <bpmn:incoming>Flow_2</bpmn:incoming>
    </bpmn:endEvent>
    <bpmn:sequenceFlow id="Flow_1" sourceRef="StartEvent_1" targetRef="Activity_1" />
    <bpmn:sequenceFlow id="Flow_2" sourceRef="Activity_1" targetRef="EndEvent_1" />
  </bpmn:process>
  <bpmndi:BPMNDiagram id="BPMNDiagram_1">
    <bpmndi:BPMNPlane id="BPMNPlane_1" bpmnElement="{process_id}">
      <bpmndi:BPMNShape id="StartEvent_1_di" bpmnElement="StartEvent_1">
        <dc:Bounds x="180" y="160" width="36" height="36" />
      </bpmndi:BPMNShape>
      <bpmndi:BPMNShape id="Activity_1_di" bpmnElement="Activity_1">
        <dc:Bounds x="270" y="148" width="150" height="60" />
      </bpmndi:BPMNShape>
      <bpmndi:BPMNShape id="EndEvent_1_di" bpmnElement="EndEvent_1">
        <dc:Bounds x="480" y="160" width="36" height="36" />
      </bpmndi:BPMNShape>
      <bpmndi:BPMNEdge id="Flow_1_di" bpmnElement="Flow_1">
        <di:waypoint x="216" y="178" />
        <di:waypoint x="270" y="178" />
      </bpmndi:BPMNEdge>
      <bpmndi:BPMNEdge id="Flow_2_di" bpmnElement="Flow_2">
        <di:waypoint x="420" y="178" />
        <di:waypoint x="480" y="178" />
      </bpmndi:BPMNEdge>
    </bpmndi:BPMNPlane>
  </bpmndi:BPMNDiagram>
</bpmn:definitions>
"""

# Seed DMN for Add file — not the old public/new_dmn_diagram.dmn. `{decision_id}`
# is replaced the same way as the BPMN template (not str.format).
_DEFAULT_DMN_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="Definitions_1" name="{decision_id}" namespace="https://m8flow.example/dmn">
  <decision id="{decision_id}" name="{decision_id}">
    <decisionTable id="DecisionTable_1">
      <input id="Input_1">
        <inputExpression id="InputExpression_1" typeRef="string">
          <text></text>
        </inputExpression>
      </input>
      <output id="Output_1" typeRef="string" />
    </decisionTable>
  </decision>
</definitions>
"""

PROCESS_MODEL_STATUS_DRAFT = "draft"
PROCESS_MODEL_STATUS_PUBLISHED = "published"
PROCESS_MODEL_STATUS_PAUSED = "paused"
PROCESS_MODEL_STATUSES = frozenset(
    {PROCESS_MODEL_STATUS_DRAFT, PROCESS_MODEL_STATUS_PUBLISHED, PROCESS_MODEL_STATUS_PAUSED}
)
# Only published models start instances; draft and paused both refuse. Paused
# is reversible and keeps its history, draft is "not ready yet" -- the split
# matters to readers of the list, not to the start guard.
PROCESS_MODEL_STARTABLE_STATUSES = frozenset({PROCESS_MODEL_STATUS_PUBLISHED})

_RESERVED_MODEL_FILE_NAMES = frozenset({"process_model.json", "process_group.json"})
_DEFAULT_CREATE_SUFFIXES = frozenset({".bpmn", ".dmn", ".json", ".md"})
_UPLOAD_SUFFIXES = _DEFAULT_CREATE_SUFFIXES | {".txt", ".xml", ".svg", ".html", ".css"}


def save(
    session: Session, *, path: str, xml: str, tenant_id: str, user_id: int, file_name: str | None = None
) -> None:
    """Import the BPMN definition and write it to disk. When the caller knows
    the real on-disk filename (e.g. update_file(), where a template-created
    model kept its template's original filename), pass it as `file_name` --
    otherwise the write falls back to process_model.json's primary_file_name,
    then to {leaf-of-path}.bpmn for a genuinely new model with no metadata
    yet. Guessing the leaf name unconditionally (the old behavior) wrote a
    phantom {leaf}.bpmn alongside the real file for every non-default-named
    model.

    The tenant transaction lock intentionally spans core import, the BPMN file
    write, and timer-job reconciliation. The import creates scheduler rows and
    reconciliation chooses the active definition; allowing a scheduler poll or
    another save between those steps could expose a definition/job set that does
    not match the catalog file being saved. BPMN files are small, so the bounded
    write cost is preferable to splitting this consistency boundary."""
    _reject_unsupported_constructs(xml)
    source_dmn_xml = model_dmn_xml(
        tenant_id=tenant_id,
        process_model_identifier=path,
        bpmn_xml=xml,
    )
    # Serialize the core import and the subsequent timer-job reconciliation
    # with both other catalog writes and the scheduler poller. Otherwise two
    # concurrent saves of a published model can each import a definition and
    # briefly expose both sets of timer-start jobs to the poller.
    versions.lock_tenant(session, tenant_id)
    definition = workflow.import_definition(
        session,
        tenant_id=tenant_id,
        user_id=user_id,
        bpmn_identifier=path,
        source_bpmn_xml=xml,
        source_dmn_xml=source_dmn_xml,
        bpmn_name=Path(path).name,
    )
    disk_path = (
        _resolved_inside_tenant(tenant_id, path, file_name, **_MODEL_PATH_ERROR)
        if file_name
        else _model_file_path(tenant_id, path)
    )
    # A named-file update can import a secondary BPMN definition. Only make
    # that definition active when it is the model's primary BPMN; otherwise
    # reconciliation must resolve the primary definition from the catalog and
    # retain its timer-start schedule.
    primary_file_name = _primary_bpmn_file_name_for_save(
        session,
        tenant_id=tenant_id,
        process_model_identifier=path,
        fallback_file_name=disk_path.name,
    )
    is_primary_file = disk_path.name == primary_file_name
    disk_path.parent.mkdir(parents=True, exist_ok=True)
    # Use binary I/O so Windows does not translate LF to CRLF. Uploaded file
    # bytes must remain byte-for-byte identical after the BPMN re-import.
    disk_path.write_bytes(xml.encode("utf-8"))
    workflow.reconcile_process_model_timer_starts(
        session,
        tenant_id=tenant_id,
        process_model_identifier=path,
        status=process_model_status(
            tenant_id=tenant_id,
            process_model_identifier=path,
        ),
        user_id=user_id,
        active_definition_id=definition.id if is_primary_file else None,
        tenant_lock_held=True,
    )


def _primary_bpmn_file_name_for_save(
    session: Session,
    *,
    tenant_id: str,
    process_model_identifier: str,
    fallback_file_name: str,
) -> str:
    """Resolve the model's primary BPMN filename before a named-file save.

    A versioned working copy is authoritative when present. Legacy models use
    their metadata, then the same first-BPMN fallback as schedule
    reconciliation. A new model with no BPMN yet treats the file being saved
    as primary.
    """
    model = versions.state(session, tenant_id, process_model_identifier)
    if model is not None and not model.deleted:
        primary = versions.primary_bpmn(model.working, process_model_identifier)
        return primary or fallback_file_name

    model_dir = _resolved_inside_tenant(
        tenant_id, process_model_identifier, **_MODEL_PATH_ERROR
    )
    metadata = _tenant_json(
        tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR
    )
    primary = metadata.get("primary_file_name")
    if isinstance(primary, str) and primary.strip():
        return primary.strip()
    return _first_bpmn_name(model_dir) or fallback_file_name


def is_process_model_identifier(path: str, tenant_id: str | None = None) -> bool:
    from flask import g

    tenant = tenant_id or getattr(g, "m8flow_tenant_id", None) or "default"
    return model_exists(tenant_id=tenant, process_model_identifier=path)


def _legacy_model_exists(tenant: str, path: str) -> bool:
    try:
        model_dir = _resolved_inside_tenant(tenant, path, **_MODEL_PATH_ERROR)
    except ApiError:
        return False
    if not model_dir.is_dir():
        return False
    # list_models keys off any *.bpmn in the directory. Template-created models
    # keep the template BPMN filename (e.g. wfh-approval.bpmn), not {leaf}.bpmn.
    return any(model_dir.glob("*.bpmn"))


def is_process_group_identifier(group: str, tenant_id: str | None = None) -> bool:
    from flask import g

    tenant = tenant_id or getattr(g, "m8flow_tenant_id", None) or "default"
    return process_group_exists(tenant_id=tenant, group_id=group)


def delete_process_model(*, tenant_id: str, process_model_identifier: str) -> None:
    """Remove a process model's directory from the tenant's spec dir.
    Destructive and non-reversible from the API. Callers must have already
    checked permissions and that no process instances reference the model —
    this only touches the on-disk BPMN spec, not the DB.

    Path-traversal guarded: the resolved target must stay inside the tenant's
    own models root, mirroring validate_leaf_file_name's concern for the
    file-level routes.
    """
    target = _resolved_inside_tenant(tenant_id, process_model_identifier, **_MODEL_PATH_ERROR)
    if not target.is_dir():
        raise ApiError("not_found", "Process model not found", 404)

    shutil.rmtree(target)


def add_process_model(process_model_info: Any, *, tenant_id: str | None = None) -> None:
    from flask import g

    tenant = tenant_id or getattr(g, "m8flow_tenant_id", None) or "default"
    model_id = process_model_info["id"] if isinstance(process_model_info, dict) else getattr(process_model_info, "id")
    _resolved_inside_tenant(tenant, model_id, **_MODEL_PATH_ERROR).mkdir(parents=True, exist_ok=True)
    if isinstance(process_model_info, dict):
        _write_process_model_json(tenant, model_id, process_model_info)


def save_process_model(process_model_info: Any, *, tenant_id: str | None = None) -> None:
    add_process_model(process_model_info, tenant_id=tenant_id)


def update_file(process_model_info: Any, file_name: str, content: bytes, *, tenant_id: str | None = None) -> Path:
    from flask import g

    tenant = tenant_id or getattr(g, "m8flow_tenant_id", None) or "default"
    model_id = process_model_info["id"] if isinstance(process_model_info, dict) else getattr(process_model_info, "id")
    path = write_spec_file(tenant_id=tenant, path=model_id, file_name=file_name, content=content)
    if file_name.lower().endswith((".bpmn", ".dmn")):
        from m8flow_backend.db import current_session
        from m8flow_backend.auth import require_current_user

        user = require_current_user()
        if file_name.lower().endswith(".bpmn"):
            xml = content.decode("utf-8") if isinstance(content, bytes) else content
            save(current_session(), path=model_id, xml=xml, tenant_id=tenant, user_id=user.id, file_name=file_name)
        else:
            bpmn_path = _model_file_path(tenant, model_id)
            if bpmn_path.is_file():
                save(
                    current_session(),
                    path=model_id,
                    xml=bpmn_path.read_text(encoding="utf-8"),
                    tenant_id=tenant,
                    user_id=user.id,
                    file_name=bpmn_path.name,
                )
    return path


def validate_leaf_file_name(file_name: str) -> str:
    """A model file name must be a single path segment inside its own model
    directory — reject path traversal / absolute paths / empty names.

    pathlib silently discards the left operand of `/` when the right side is
    absolute (`Path("/a/b") / "/etc/passwd" == Path("/etc/passwd")`), so an
    unvalidated file_name could otherwise escape the tenant's model root.
    Public (not `_`-prefixed): also called from the file-content routes in
    processes_controller.py before either reading or writing.
    """
    if not file_name or file_name in {".", ".."} or "/" in file_name or "\\" in file_name:
        raise ApiError("invalid_file_name", "Invalid file name", 400)
    return file_name


def read_model_file(*, tenant_id: str, process_model_identifier: str, file_name: str) -> bytes | None:
    """Raw bytes of one named file inside an existing process model directory.

    Returns None (not an error) when the file doesn't exist — callers decide
    the 404. Does not check model_exists(); callers that need a distinct
    "model not found" vs "file not found" response should check that first.
    """
    validate_leaf_file_name(file_name)
    model = versioned.read_state(tenant_id, process_model_identifier)
    if model is not None:
        return None if model.deleted else versions.read_file(model.working, file_name)
    try:
        path = _resolved_inside_tenant(tenant_id, process_model_identifier, file_name, **_MODEL_PATH_ERROR)
    except ApiError:
        return None
    if not path.is_file():
        return None
    return path.read_bytes()


def read_primary_bpmn(*, tenant_id: str, process_model_identifier: str) -> tuple[str, str] | None:
    """(file name, XML) of a model's primary BPMN on disk; None when it has none.

    Traversal-guarded: the caller imports what this returns, so an id, a
    `primary_file_name`, or a symlink that escapes the tenant's models root must
    not pull in another tenant's file.
    """
    try:
        model_dir = _resolved_inside_tenant(tenant_id, process_model_identifier, **_MODEL_PATH_ERROR)
        if not model_dir.is_dir():
            return None
        path = _model_file_path(tenant_id, process_model_identifier)
        if not path.is_file():
            name = _first_bpmn_name(model_dir)
            if not name:
                return None
            path = _resolved_inside_tenant(tenant_id, process_model_identifier, name, **_MODEL_PATH_ERROR)
    except ApiError:
        LOGGER.warning(
            "Rejected model path outside tenant %s models root: %r",
            sanitize_log_value(tenant_id),
            sanitize_log_value(process_model_identifier),
        )
        return None
    # Read what was checked: `path` is realpath'd (no symlinks), so re-pointing
    # the file's symlink after this check cannot redirect the read.
    try:
        xml = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None  # deleted since the checks above: same 404 as never there
    except UnicodeDecodeError as exc:
        raise ApiError("invalid_file_content", "File is not valid UTF-8", 400) from exc
    _reject_unsupported_constructs(xml, authoring=False)
    return path.name, xml


def write_spec_file(*, tenant_id: str, path: str, file_name: str, content: bytes) -> Path:
    target = _resolved_inside_tenant(tenant_id, path, file_name, **_MODEL_PATH_ERROR)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


def legacy_model_ids(group: str | None = None, *, tenant_id: str) -> list[str]:
    root = _tenant_models_root(tenant_id)
    if not root.exists():
        return []
    try:
        search_root = _resolved_inside_tenant(tenant_id, group, **_GROUP_PATH_ERROR) if group else root
    except ApiError:
        return []
    if not search_root.exists():
        return []
    models: list[str] = []
    for bpmn_file in search_root.rglob("*.bpmn"):
        relative = bpmn_file.parent.relative_to(root).as_posix()
        models.append(relative)
    return sorted(set(models))


def list_models(group: str | None = None, *, tenant_id: str, session: Session | None = None) -> list[str]:
    ids = set(legacy_model_ids(group, tenant_id=tenant_id))
    session = session or versions.request_session()
    if session is not None:
        for model in versions.states(session, tenant_id):
            if group and not model.model_id.startswith(f"{group}/"):
                continue
            if model.deleted:
                ids.discard(model.model_id)
            else:
                ids.add(model.model_id)
    return sorted(ids)


def read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def process_model_display_name(*, tenant_id: str, process_model_identifier: str) -> str:
    """Read the catalog display name, falling back to the model path's leaf."""
    model = versioned.read_state(tenant_id, process_model_identifier)
    if model is not None:
        return model.display_name
    meta = _tenant_json(tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR)
    return _display_name_from_meta(meta, process_model_identifier)


def _display_name_from_meta(meta: dict[str, Any], identifier: str) -> str:
    display = meta.get("display_name")
    if isinstance(display, str) and display.strip():
        return display.strip()
    return identifier.rstrip("/").split("/")[-1]


def process_model_status(*, tenant_id: str, process_model_identifier: str) -> str:
    """Lifecycle status from process_model.json; absent/unknown reads as published.

    Published -- not draft -- is the default on purpose. Models that predate
    this field were all startable, so reading them as draft would make every
    existing model in every deployment refuse to start on upgrade. Defaulting
    to published keeps them working with no backfill; models created from here
    on get an explicit `draft` written at creation (see create_process_model),
    so new work still starts in draft as designed.
    """
    model = versioned.read_state(tenant_id, process_model_identifier)
    if model is not None:
        return PROCESS_MODEL_STATUS_DRAFT if model.deleted else model.status
    meta = _tenant_json(tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR)
    return _status_from_meta(meta)


def _status_from_meta(meta: dict[str, Any]) -> str:
    status = meta.get("status")
    if isinstance(status, str) and status.strip() in PROCESS_MODEL_STATUSES:
        return status.strip()
    return PROCESS_MODEL_STATUS_PUBLISHED


def process_group_id_for_model(process_model_identifier: str) -> str:
    """Parent path of a model id; empty string when the model sits at the tenant root."""
    if "/" not in process_model_identifier:
        return ""
    return process_model_identifier.rsplit("/", 1)[0]


def process_group_display_name(*, tenant_id: str, group_id: str) -> str:
    if not group_id:
        return ""
    meta = _tenant_json(tenant_id, group_id, "process_group.json", **_GROUP_PATH_ERROR)
    return _display_name_from_meta(meta, group_id)


def _tenant_ids_for_fanout(tenant_id: str | None) -> list[str]:
    """``[tenant_id]`` normally; every registered tenant when it is None.

    None means "all tenants" and is only ever produced by
    ``auth.resolve_read_tenant_id`` for a verified super-admin.

    Registry-driven rather than a scan of the spec root on purpose: a stray
    directory there (a backup, a partial sync, a deleted tenant's leftovers)
    is not a tenant, and listing one would invent a browsable scope with no
    name and no authorization story. A registered tenant with no directory
    just yields no rows.
    """
    if tenant_id is not None:
        return [tenant_id]
    from m8flow_backend.services.tenant_service import TenantService

    # ponytail: one get_all_tenants() per all-tenants catalog request; cache
    # per-request on g if the tenant count ever makes this measurable.
    return [tenant.id for tenant in TenantService.get_all_tenants()]


def list_model_rows(*, tenant_id: str | None, group: str | None = None) -> list[dict[str, Any]]:
    """Disk-backed model rows for the designer Processes list (no instance stats).

    ``tenant_id`` None fans out over every tenant; each row carries its own
    ``tenant_id`` so identical model identifiers in different tenants stay
    distinguishable (they collide by design -- the identifier is a path).

    Reads each model's process_model.json and each group's process_group.json
    once, and parses BPMN only for published models: only those can start, so
    only their process ids are listed.
    """
    rows: list[dict[str, Any]] = []
    for tenant in _tenant_ids_for_fanout(tenant_id):
        group_names: dict[str, str] = {}
        for model_id in list_models(group, tenant_id=tenant):
            group_id = process_group_id_for_model(model_id)
            if group_id not in group_names:
                group_names[group_id] = process_group_display_name(tenant_id=tenant, group_id=group_id)
            # Same rules as process_model_status / process_model_display_name, with
            # the versioned state or the legacy process_model.json read once.
            state = versioned.read_state(tenant, model_id)
            if state is not None:
                status = PROCESS_MODEL_STATUS_DRAFT if state.deleted else state.status
                display_name = state.display_name
            else:
                meta = _tenant_json(tenant, model_id, "process_model.json", **_MODEL_PATH_ERROR)
                status = _status_from_meta(meta)
                display_name = _display_name_from_meta(meta, model_id)
            rows.append(
                {
                    "id": model_id,
                    "tenant_id": tenant,
                    "bpmn_processes": (
                        _bpmn_processes_for_model(tenant_id=tenant, process_model_identifier=model_id)
                        if status == PROCESS_MODEL_STATUS_PUBLISHED
                        else []
                    ),
                    "display_name": display_name,
                    "group_id": group_id,
                    "group_display_name": group_names[group_id],
                    "status": status,
                    **versioned.version_fields(tenant, model_id, status),
                }
            )
    return rows


def _bpmn_processes_for_model(*, tenant_id: str, process_model_identifier: str) -> list[dict[str, str]]:
    """Return every BPMN process id and its file within a catalog model."""
    processes: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    session = versions.request_session()
    model = versions.state(session, tenant_id, process_model_identifier)
    if model is not None:
        entry = versions.release(session, model, model.latest_version) if model.status == "published" else None
        if entry is None:
            return []
        contents = entry.contents
    else:
        legacy = versions.legacy_model(tenant_id, process_model_identifier)
        if legacy is None:
            return []
        contents = legacy[1]
    for file_name in versions.bpmn_names(contents):
        source = versions.read_file(contents, file_name)
        if source is None:
            continue
        try:
            root = SafeElementTree.fromstring(source)
        except (ParseError, ValueError):
            continue
        for element in root.iter():
            if _xml_local_name(element.tag) != "process":
                continue
            process_id = element.get("id")
            reference = (process_id.strip(), file_name) if process_id and process_id.strip() else None
            if reference and reference not in seen:
                seen.add(reference)
                processes.append({"id": reference[0], "file_name": reference[1]})
    return processes


def _startable_primary_bpmn(*, tenant_id: str, process_model_identifier: str) -> str | None:
    """Primary BPMN of the published release (or on-disk model), or None."""
    try:
        session = versions.request_session()
        model = versions.state(session, tenant_id, process_model_identifier)
        if model is not None:
            entry = versions.release(session, model, model.latest_version) if model.status == "published" else None
            if entry is None:
                return None
            name = versions.primary_bpmn(entry.contents, entry.model_id)
            return versioned.bpmn_xml(entry.contents, name) if name else None
        primary = read_primary_bpmn(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    except ApiError:
        return None
    return primary[1] if primary else None


def model_collaboration_participants(
    *, tenant_id: str, process_model_identifier: str
) -> list[CollaborationParticipant] | None:
    xml = _startable_primary_bpmn(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    return collaboration_participants(xml) if xml else None


def model_start_conditions(*, tenant_id: str, process_model_identifier: str) -> list[str] | None:
    xml = _startable_primary_bpmn(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    return start_conditions(xml) if xml else None


def list_group_ids(*, tenant_id: str) -> list[str]:
    """Unique process-group paths: model parents ∪ dirs with process_group.json.

    Skips the empty (tenant-root) group id — root-level models still appear
    under All groups on the models list.
    """
    root = _tenant_models_root(tenant_id)
    ids: set[str] = set()
    for model_id in list_models(tenant_id=tenant_id):
        group_id = process_group_id_for_model(model_id)
        if group_id:
            ids.add(group_id)
    if root.exists():
        for meta_path in root.rglob("process_group.json"):
            rel = meta_path.parent.relative_to(root).as_posix()
            if rel and rel != ".":
                ids.add(rel)
    return sorted(ids)


def list_group_rows(*, tenant_id: str | None) -> list[dict[str, Any]]:
    """Disk-backed group rows for the designer groups picker (no instance stats).

    ``tenant_id`` None fans out over every tenant -- see ``list_model_rows``.
    """
    rows: list[dict[str, Any]] = []
    for tenant in _tenant_ids_for_fanout(tenant_id):
        for group_id in list_group_ids(tenant_id=tenant):
            meta = _tenant_json(tenant, group_id, "process_group.json", **_GROUP_PATH_ERROR)
            description = meta.get("description")
            if not isinstance(description, str):
                description = ""
            else:
                description = description.strip()
            rows.append(
                {
                    "id": group_id,
                    "tenant_id": tenant,
                    "display_name": process_group_display_name(tenant_id=tenant, group_id=group_id),
                    "description": description,
                    "model_count": len(list_models(group_id, tenant_id=tenant)),
                }
            )
    return rows


def validate_process_group_id(group_id: str) -> str:
    """A process-group id is a `/`-separated path of identifier segments.

    Path traversal, empty segments, and colon (the API's slash stand-in) are
    rejected so the resolved directory cannot leave the tenant spec dir.
    """
    if not isinstance(group_id, str) or not group_id.strip():
        raise ApiError("invalid_process_group", "Process group id is required", 400)
    cleaned = group_id.strip().strip("/")
    if not cleaned or "\\" in cleaned or ":" in cleaned:
        raise ApiError("invalid_process_group", "Invalid process group identifier", 400)
    segments = cleaned.split("/")
    if any(not _GROUP_SEGMENT_RE.match(segment) for segment in segments):
        raise ApiError("invalid_process_group", "Invalid process group identifier", 400)
    return cleaned


def process_group_exists(*, tenant_id: str, group_id: str, session: Session | None = None) -> bool:
    """True when `group_id` is a directory in the tenant catalog that is not a process model."""
    try:
        cleaned = validate_process_group_id(group_id)
        target = _resolved_inside_tenant(tenant_id, cleaned, **_GROUP_PATH_ERROR)
    except ApiError:
        return False
    if not target.is_dir():
        return False
    model = versions.state(session or versions.request_session(), tenant_id, cleaned)
    if model is not None and not model.deleted:
        return False
    # A deleted model can still have its pre-upgrade BPMN directory.
    return not _legacy_model_exists(tenant_id, cleaned)


def create_process_group(
    *,
    tenant_id: str,
    group_id: str,
    display_name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Create a process group directory and write process_group.json. No git."""
    cleaned = validate_process_group_id(group_id)
    target = _resolved_inside_tenant(tenant_id, cleaned, **_GROUP_PATH_ERROR)
    if is_process_model_identifier(cleaned, tenant_id=tenant_id):
        raise ApiError("process_model_exists", "A process model already uses this id", 409)
    if target.exists():
        raise ApiError("process_group_exists", "Process group already exists", 409)
    target.mkdir(parents=True, exist_ok=True)
    leaf = cleaned.rsplit("/", 1)[-1]
    name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else leaf
    desc = description.strip() if isinstance(description, str) else ""
    _write_process_group_json(tenant_id, cleaned, {"display_name": name, "description": desc})
    return {
        "id": cleaned,
        "display_name": name,
        "description": desc,
        "model_count": 0,
    }


def update_process_group(
    *,
    tenant_id: str,
    group_id: str,
    display_name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """Update process_group.json metadata. Id / path does not change."""
    cleaned = validate_process_group_id(group_id)
    if not process_group_exists(tenant_id=tenant_id, group_id=cleaned):
        raise ApiError("not_found", "Process group not found", 404)
    meta = _tenant_json(tenant_id, cleaned, "process_group.json", **_GROUP_PATH_ERROR)
    leaf = cleaned.rsplit("/", 1)[-1]
    if isinstance(display_name, str):
        name = display_name.strip() or leaf
    else:
        existing = meta.get("display_name")
        name = existing.strip() if isinstance(existing, str) and existing.strip() else leaf
    if isinstance(description, str):
        desc = description.strip()
    else:
        existing_desc = meta.get("description")
        desc = existing_desc.strip() if isinstance(existing_desc, str) else ""
    _write_process_group_json(tenant_id, cleaned, {"display_name": name, "description": desc})
    return {
        "id": cleaned,
        "display_name": name,
        "description": desc,
        "model_count": len(list_models(cleaned, tenant_id=tenant_id)),
    }


def delete_process_group(*, tenant_id: str, group_id: str) -> None:
    """Remove a process group directory (and nested models) from the tenant spec dir.

    Callers must have already checked permissions and that no process
    instances reference models under this group. No git commit.
    """
    cleaned = validate_process_group_id(group_id)
    target = _resolved_inside_tenant(tenant_id, cleaned, **_GROUP_PATH_ERROR)
    if not process_group_exists(tenant_id=tenant_id, group_id=cleaned):
        raise ApiError("not_found", "Process group not found", 404)
    shutil.rmtree(target)


def validate_process_model_leaf(leaf_id: str) -> str:
    """A process-model id is a single path segment (the leaf under its group)."""
    cleaned = validate_process_group_id(leaf_id) if isinstance(leaf_id, str) else ""
    if not cleaned or "/" in cleaned:
        raise ApiError("invalid_process_model", "Process model id must be a single path segment", 400)
    return cleaned


def process_model_identifier_from_path_param(modified: str | None) -> str:
    """Decode colon-encoded model paths consistently for routing and RBAC."""
    value = modified or ""
    for _ in range(4):
        decoded = unquote(value)
        if decoded == value:
            return decoded.replace(":", "/")
        value = decoded
    raise ApiError("invalid_process_model", "Process model path is encoded too deeply.", 400)


def slugify_process_model_leaf(display_name: str) -> str:
    """URL-friendly leaf id from a display name. Empty if nothing usable remains.

    Matches the previous product: lowercase, whitespace to hyphens, keep
    ``[a-z0-9_-]``, collapse repeated hyphens. The result is a valid
    ``_GROUP_SEGMENT_RE`` segment when non-empty.
    """
    if not isinstance(display_name, str):
        return ""
    slug = display_name.strip().lower()
    slug = re.sub(r"\s+", "-", slug)
    slug = re.sub(r"[^a-z0-9_-]", "", slug)
    slug = re.sub(r"-+", "-", slug)
    return slug.strip("-_")


def resolve_process_model_leaf(*, leaf_id: str, display_name: str | None) -> str:
    """Use an explicit leaf id, or slugify one from the display name."""
    raw = leaf_id.strip() if isinstance(leaf_id, str) else ""
    if raw:
        return validate_process_model_leaf(raw)
    slug = slugify_process_model_leaf(display_name or "")
    if not slug:
        raise ApiError(
            "invalid_process_model",
            "Process model id is required, or provide a display name to generate one",
            400,
        )
    return validate_process_model_leaf(slug)


def default_bpmn_xml(*, process_id: str) -> str:
    return _DEFAULT_BPMN_TEMPLATE.replace("{process_id}", process_id)


def _bpmn_process_id(leaf: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", leaf)
    if not cleaned or not re.match(r"^[A-Za-z_]", cleaned):
        return f"Process_{cleaned or 'model'}"
    return cleaned


def create_process_model(
    session: Session,
    *,
    tenant_id: str,
    group_id: str,
    leaf_id: str,
    display_name: str | None = None,
    description: str | None = None,
    user_id: int,
) -> dict[str, Any]:
    """Create a process model under an existing group, with a default BPMN. No git.

    ``leaf_id`` may be empty: the leaf is then slugified from ``display_name``.
    """
    group = validate_process_group_id(group_id)
    leaf = resolve_process_model_leaf(leaf_id=leaf_id, display_name=display_name)
    if not process_group_exists(tenant_id=tenant_id, group_id=group):
        raise ApiError("not_found", "Process group not found", 404)
    model_id = f"{group}/{leaf}"
    target = _resolved_inside_tenant(tenant_id, model_id, **_MODEL_PATH_ERROR)
    if model_exists(tenant_id=tenant_id, process_model_identifier=model_id) or target.exists():
        raise ApiError("process_model_exists", "Process model already exists", 409)
    name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else leaf
    desc = description.strip() if isinstance(description, str) else ""
    process_id = _bpmn_process_id(leaf)
    file_name = f"{leaf}.bpmn"
    xml = default_bpmn_xml(process_id=process_id)
    _reject_unsupported_constructs(xml)
    # Create FS metadata + BPMN after DB import. If anything fails mid-way, remove the
    # new model directory so a later create is not blocked by a ghost target.exists().
    try:
        workflow.import_definition(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            bpmn_identifier=model_id,
            source_bpmn_xml=xml,
            bpmn_name=file_name,
        )
        add_process_model(
            {
                "id": model_id,
                "display_name": name,
                "description": desc,
                # Explicit so new models start in draft even though an absent
                # status reads as published for pre-existing models.
                "status": PROCESS_MODEL_STATUS_DRAFT,
                "primary_file_name": file_name,
                "primary_process_id": process_id,
            },
            tenant_id=tenant_id,
        )
        write_spec_file(
            tenant_id=tenant_id, path=model_id, file_name=file_name, content=xml.encode("utf-8")
        )
    except Exception:
        if target.exists():
            shutil.rmtree(target)
        raise
    identity = get_model_identity(tenant_id=tenant_id, process_model_identifier=model_id)
    if identity is None:
        raise ApiError("not_found", "Process model not found", 404)
    return identity


# draft -> paused is the only pair left out: pausing something that was never
# published has no meaning. Re-requesting the current status is a no-op rather
# than a 400, so a double-clicked Publish doesn't surface an error.
_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    PROCESS_MODEL_STATUS_DRAFT: frozenset({PROCESS_MODEL_STATUS_PUBLISHED}),
    PROCESS_MODEL_STATUS_PUBLISHED: frozenset(
        {PROCESS_MODEL_STATUS_PAUSED, PROCESS_MODEL_STATUS_DRAFT}
    ),
    PROCESS_MODEL_STATUS_PAUSED: frozenset(
        {PROCESS_MODEL_STATUS_PUBLISHED, PROCESS_MODEL_STATUS_DRAFT}
    ),
}


def _validated_status_transition(*, current: str, requested: str) -> str:
    candidate = requested.strip() if isinstance(requested, str) else ""
    if candidate not in PROCESS_MODEL_STATUSES:
        raise ApiError(
            "invalid_status",
            f"Unknown process model status: {requested!r}",
            400,
        )
    if candidate == current:
        return candidate
    if candidate not in _STATUS_TRANSITIONS.get(current, frozenset()):
        raise ApiError(
            "invalid_status_transition",
            f"Cannot change process model status from {current} to {candidate}",
            400,
        )
    return candidate


def update_process_model_metadata(
    *,
    tenant_id: str,
    process_model_identifier: str,
    display_name: str | None = None,
    description: str | None = None,
    primary_file_name: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Update process_model.json metadata. Id / group / files do not change."""
    if not model_exists(tenant_id=tenant_id, process_model_identifier=process_model_identifier):
        raise ApiError("not_found", "Process model not found", 404)
    meta = _tenant_json(tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR)
    leaf = process_model_identifier.rsplit("/", 1)[-1]
    if isinstance(display_name, str):
        name = display_name.strip() or leaf
    else:
        existing = meta.get("display_name")
        name = existing.strip() if isinstance(existing, str) and existing.strip() else leaf
    if isinstance(description, str):
        desc = description.strip()
    else:
        existing_desc = meta.get("description")
        desc = existing_desc.strip() if isinstance(existing_desc, str) else ""
    primary = meta.get("primary_file_name")
    primary_name = primary.strip() if isinstance(primary, str) else ""
    if isinstance(primary_file_name, str):
        candidate = validate_leaf_file_name(primary_file_name.strip())
        file_path = _resolved_inside_tenant(tenant_id, process_model_identifier, candidate, **_MODEL_PATH_ERROR)
        if not file_path.is_file():
            raise ApiError("invalid_primary_file", "Primary file not found in this process model", 400)
        primary_name = candidate
    # Carried forward explicitly: this payload is rebuilt from scratch, so a
    # status left out here would be wiped by every rename / description edit.
    current_status = process_model_status(
        tenant_id=tenant_id, process_model_identifier=process_model_identifier
    )
    if status is None:
        next_status = current_status
    else:
        next_status = _validated_status_transition(current=current_status, requested=status)
    payload: dict[str, Any] = {
        "display_name": name,
        "description": desc,
        "status": next_status,
    }
    if primary_name:
        payload["primary_file_name"] = primary_name
    if isinstance(meta.get("primary_process_id"), str) and meta["primary_process_id"].strip():
        payload["primary_process_id"] = meta["primary_process_id"].strip()
    _write_process_model_json(tenant_id, process_model_identifier, payload)
    identity = get_model_identity(tenant_id=tenant_id, process_model_identifier=process_model_identifier)
    if identity is None:
        raise ApiError("not_found", "Process model not found", 404)
    return identity


def _first_bpmn_name(model_dir: Path) -> str:
    # A first save can resolve the model directory before it has been created.
    # Treat that as an empty model so callers can fall back to the filename
    # being saved; Path.iterdir() raises FileNotFoundError for this valid case.
    if not model_dir.is_dir():
        return ""
    names = sorted(
        path.name
        for path in model_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".bpmn"
    )
    return names[0] if names else ""


def copy_process_model(
    session: Session,
    *,
    tenant_id: str,
    source_identifier: str,
    leaf_id: str,
    display_name: str | None,
    user_id: int,
) -> dict[str, Any]:
    """Duplicate a process model under the same group. Copies files; not instances. No git."""
    if not model_exists(tenant_id=tenant_id, process_model_identifier=source_identifier):
        raise ApiError("not_found", "Process model not found", 404)
    group = process_group_id_for_model(source_identifier)
    leaf = validate_process_model_leaf(leaf_id)
    dest_id = f"{group}/{leaf}" if group else leaf
    dest = _resolved_inside_tenant(tenant_id, dest_id, **_MODEL_PATH_ERROR)
    if model_exists(tenant_id=tenant_id, process_model_identifier=dest_id) or dest.exists():
        raise ApiError("process_model_exists", "Process model already exists", 409)
    source_dir = _resolved_inside_tenant(tenant_id, source_identifier, **_MODEL_PATH_ERROR)
    dest.mkdir(parents=True)
    try:
        for path in source_dir.iterdir():
            if path.is_file() and path.name != "process_model.json":
                shutil.copy2(path, dest / path.name)
        source_meta = read_json_file(source_dir / "process_model.json")
        name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else leaf
        existing_desc = source_meta.get("description")
        desc = existing_desc.strip() if isinstance(existing_desc, str) else ""
        primary = source_meta.get("primary_file_name")
        primary_name = primary.strip() if isinstance(primary, str) else ""
        if primary_name:
            try:
                if not _resolved_inside_tenant(tenant_id, dest_id, primary_name, **_MODEL_PATH_ERROR).is_file():
                    primary_name = ""
            except ApiError:
                primary_name = ""
        if not primary_name:
            primary_name = _first_bpmn_name(dest)
        # A copy always starts as draft -- duplicating a published model must
        # not silently make the untested duplicate startable too.
        payload: dict[str, Any] = {
            "display_name": name,
            "description": desc,
            "status": PROCESS_MODEL_STATUS_DRAFT,
        }
        if primary_name:
            payload["primary_file_name"] = primary_name
        process_id = source_meta.get("primary_process_id")
        if isinstance(process_id, str) and process_id.strip():
            payload["primary_process_id"] = process_id.strip()
        _write_process_model_json(tenant_id, dest_id, payload)
        bpmn_name = primary_name if primary_name.lower().endswith(".bpmn") else _first_bpmn_name(dest)
        if bpmn_name:
            try:
                xml_path = _resolved_inside_tenant(tenant_id, dest_id, bpmn_name, **_MODEL_PATH_ERROR)
                xml = xml_path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                raise ApiError("invalid_file_content", "File is not valid UTF-8", 400) from exc
            _reject_unsupported_constructs(xml)
            workflow.import_definition(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                bpmn_identifier=dest_id,
                source_bpmn_xml=xml,
                source_dmn_xml=model_dmn_xml(
                    tenant_id=tenant_id,
                    process_model_identifier=dest_id,
                    bpmn_xml=xml,
                ),
                bpmn_name=bpmn_name,
            )
    except Exception:
        if dest.exists():
            shutil.rmtree(dest)
        raise
    identity = get_model_identity(tenant_id=tenant_id, process_model_identifier=dest_id)
    if identity is None:
        raise ApiError("not_found", "Process model not found", 404)
    return identity


def default_dmn_xml(*, decision_id: str) -> str:
    return _DEFAULT_DMN_TEMPLATE.replace("{decision_id}", decision_id)


def _file_suffix(file_name: str) -> str:
    lower = file_name.lower()
    dot = lower.rfind(".")
    return lower[dot:] if dot >= 0 else ""


def _default_file_bytes(file_name: str) -> bytes:
    suffix = _file_suffix(file_name)
    stem = file_name[: -len(suffix)] if suffix else file_name
    if suffix == ".bpmn":
        return default_bpmn_xml(process_id=_bpmn_process_id(stem)).encode("utf-8")
    if suffix == ".dmn":
        return default_dmn_xml(decision_id=_bpmn_process_id(stem)).encode("utf-8")
    if suffix == ".json":
        return b"{}\n"
    if suffix == ".md":
        return b""
    return b""


def _file_payload(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "name": path.name,
        "size_bytes": int(stat.st_size),
        "updated_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }


def create_model_file(
    session: Session,
    *,
    tenant_id: str,
    process_model_identifier: str,
    file_name: str,
    content: bytes | None,
    user_id: int,
) -> dict[str, Any]:
    """Create one file in an existing process model. No git. .bpmn is imported."""
    if not model_exists(tenant_id=tenant_id, process_model_identifier=process_model_identifier):
        raise ApiError("not_found", "Process model not found", 404)
    name = validate_leaf_file_name(file_name.strip() if isinstance(file_name, str) else "")
    if name.lower() in _RESERVED_MODEL_FILE_NAMES:
        raise ApiError("reserved_file_name", "That file name is reserved", 400)
    suffix = _file_suffix(name)
    if content is None:
        if suffix not in _DEFAULT_CREATE_SUFFIXES:
            raise ApiError(
                "unsupported_file_type",
                "Add file without content must be .bpmn, .dmn, .json, or .md",
                400,
            )
        body = _default_file_bytes(name)
    else:
        if suffix not in _UPLOAD_SUFFIXES:
            raise ApiError("unsupported_file_type", "That file type is not allowed", 400)
        if not content:
            raise ApiError("missing_content", "Request body is required", 400)
        body = content
    target = _resolved_inside_tenant(tenant_id, process_model_identifier, name, **_MODEL_PATH_ERROR)
    if target.exists():
        raise ApiError("file_exists", "A file with this name already exists", 409)
    if suffix == ".bpmn":
        try:
            xml = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError("invalid_file_content", "File is not valid UTF-8", 400) from exc
        _reject_unsupported_constructs(xml)
        workflow.import_definition(
            session,
            tenant_id=tenant_id,
            user_id=user_id,
            bpmn_identifier=process_model_identifier,
            source_bpmn_xml=xml,
            source_dmn_xml=model_dmn_xml(
                tenant_id=tenant_id,
                process_model_identifier=process_model_identifier,
                bpmn_xml=xml,
            ),
            bpmn_name=name,
        )
    elif suffix == ".dmn":
        try:
            dmn_xml = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError("invalid_file_content", "DMN file is not valid UTF-8", 400) from exc
        # Checked here: the import below only parses this file when the BPMN calls it.
        if _dmn_decision_id(dmn_xml) is None:
            raise ApiError("invalid_file_content", "DMN file must be DMN XML with a decision", 400)
        bpmn_path = _model_file_path(tenant_id, process_model_identifier)
        if bpmn_path.is_file():
            bpmn_xml = bpmn_path.read_text(encoding="utf-8")
            workflow.import_definition(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                bpmn_identifier=process_model_identifier,
                source_bpmn_xml=bpmn_xml,
                source_dmn_xml=model_dmn_xml(
                    tenant_id=tenant_id,
                    process_model_identifier=process_model_identifier,
                    bpmn_xml=bpmn_xml,
                    pending={name: dmn_xml},
                ),
                bpmn_name=bpmn_path.name,
            )
    write_spec_file(
        tenant_id=tenant_id, path=process_model_identifier, file_name=name, content=body
    )
    return _file_payload(target)


def delete_model_file(*, tenant_id: str, process_model_identifier: str, file_name: str) -> None:
    """Remove one file from a process model. Primary file is 409. No git."""
    if not model_exists(tenant_id=tenant_id, process_model_identifier=process_model_identifier):
        raise ApiError("not_found", "Process model not found", 404)
    name = validate_leaf_file_name(file_name)
    if name.lower() in _RESERVED_MODEL_FILE_NAMES:
        raise ApiError("reserved_file_name", "That file name is reserved", 400)
    path = _resolved_inside_tenant(tenant_id, process_model_identifier, name, **_MODEL_PATH_ERROR)
    if not path.is_file():
        raise ApiError("not_found", f"File not found: {name}", 404)
    meta = _tenant_json(tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR)
    primary = meta.get("primary_file_name")
    primary_name = primary.strip() if isinstance(primary, str) else ""
    if primary_name and path.name == primary_name:
        raise ApiError(
            "cannot_delete_primary",
            "Set another file as primary before deleting this one.",
            409,
        )
    path.unlink()


def model_exists(
    *, tenant_id: str, process_model_identifier: str, session: Session | None = None,
) -> bool:
    model = versions.state(session or versions.request_session(), tenant_id, process_model_identifier)
    if model is not None:
        return not model.deleted
    return _legacy_model_exists(tenant_id, process_model_identifier)


def model_dmn_xml(
    *,
    tenant_id: str,
    process_model_identifier: str,
    bpmn_xml: str,
    pending: dict[str, str] | None = None,
) -> str | None:
    """The model DMN source core imports alongside `bpmn_xml`.

    Core takes one DMN document per definition and Spiff registers only its
    first decision, so this is the file whose decision a business rule task of
    `bpmn_xml` calls. Taking the first file by name regardless broke Start with
    "No DMN Diagram available" as soon as a model had a second DMN.
    With no decision called, the first file by name, as before. `pending` maps
    file name -> XML for a DMN not yet written to disk.
    """
    model_dir = _resolved_inside_tenant(tenant_id, process_model_identifier, **_MODEL_PATH_ERROR)
    try:
        sources = {path.name: path.read_text(encoding="utf-8") for path in model_dir.glob("*.dmn") if path.is_file()}
    except UnicodeDecodeError as exc:
        raise ApiError("invalid_file_content", "DMN file is not valid UTF-8", 400) from exc
    sources.update(pending or {})
    return select_dmn_xml(sources, bpmn_xml)


def select_dmn_xml(sources: dict[str, str], bpmn_xml: str) -> str | None:
    if not sources:
        return None
    called = _called_decision_ids(bpmn_xml)
    names = sorted(sources)
    # ponytail: one DMN per definition is core's limit -- a BPMN calling decisions
    # from two files still gets only the first; lift it in m8flow-core if needed.
    return sources[next((name for name in names if _dmn_decision_id(sources[name]) in called), names[0])]


def _xml_local_name(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _called_decision_ids(bpmn_xml: str) -> set[str]:
    """Decisions the BPMN's business rule tasks call: `spiffworkflow:calledDecisionId`,
    the reference core's Spiff parser resolves."""
    try:
        root = SafeElementTree.fromstring(bpmn_xml)
    except (ParseError, ValueError):
        return set()
    return {(el.text or "").strip() for el in root.iter() if _xml_local_name(el.tag) == "calledDecisionId"}


def _dmn_decision_id(dmn_xml: str) -> str | None:
    """Id of the DMN's first decision -- the only one Spiff registers per document."""
    try:
        root = SafeElementTree.fromstring(dmn_xml)
    except (ParseError, ValueError):
        return None
    return next((el.get("id") for el in root if _xml_local_name(el.tag) == "decision"), None)


def process_model_description(*, tenant_id: str, process_model_identifier: str) -> str:
    model = versioned.read_state(tenant_id, process_model_identifier)
    if model is not None:
        return model.description
    meta = _tenant_json(tenant_id, process_model_identifier, "process_model.json", **_MODEL_PATH_ERROR)
    description = meta.get("description")
    if isinstance(description, str):
        return description.strip()
    return ""


def list_model_files(*, tenant_id: str, process_model_identifier: str) -> list[dict[str, Any]]:
    """Files in the model directory (not recursive). Marks primary via process_model.json."""
    model = versioned.read_state(tenant_id, process_model_identifier)
    if model is not None:
        return [] if model.deleted else [
            versioned.file_row(model, name) for name in sorted(model.working["files"], key=str.lower)
        ]
    try:
        model_dir = _resolved_inside_tenant(tenant_id, process_model_identifier, **_MODEL_PATH_ERROR)
    except ApiError:
        return []
    if not model_dir.is_dir():
        return []
    meta = read_json_file(model_dir / "process_model.json")
    primary = meta.get("primary_file_name")
    primary_name = primary.strip() if isinstance(primary, str) else ""
    files: list[dict[str, Any]] = []
    for path in sorted(model_dir.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file():
            continue
        if path.name in {"process_model.json"}:
            continue
        try:
            stat = path.stat()
        except OSError:
            # File removed/renamed between iterdir() and stat(); skip it
            # rather than fail the whole listing for a benign race.
            LOGGER.debug("Skipping unstat-able file %s while listing process model files", path, exc_info=True)
            continue
        row: dict[str, Any] = {
            "name": path.name,
            "size_bytes": int(stat.st_size),
            "updated_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            "primary": bool(primary_name) and path.name == primary_name,
        }
        if path.suffix.lower() == ".dmn":
            # What a business rule task's calledDecisionId must name; the designer's
            # decision dropdown offers it instead of the file name.
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = None
            row["decision_id"] = _dmn_decision_id(text) if text is not None else None
            # Every decision in the file; ``decision_id`` stays the first one.
            from m8flow_backend.catalog.dmn_decisions import decision_summaries

            row["decisions"] = decision_summaries(text) if text is not None else []
        files.append(row)
    return files


def get_model_identity(
    *, tenant_id: str | None, process_model_identifier: str
) -> dict[str, Any] | None:
    """Identity + group + description for one model, or None if missing.

    ``tenant_id`` None resolves the owning tenant by looking through every
    registered tenant, and the returned ``tenant_id`` is what callers must use
    for their follow-up reads -- so an all-tenants lookup still reads exactly
    one tenant's files.
    """
    resolved: str | None = None
    for tenant in _tenant_ids_for_fanout(tenant_id):
        if model_exists(tenant_id=tenant, process_model_identifier=process_model_identifier):
            resolved = tenant
            break
    if resolved is None:
        return None
    group_id = process_group_id_for_model(process_model_identifier)
    status = process_model_status(tenant_id=resolved, process_model_identifier=process_model_identifier)
    return {
        "id": process_model_identifier,
        "tenant_id": resolved,
        "display_name": process_model_display_name(
            tenant_id=resolved, process_model_identifier=process_model_identifier
        ),
        "description": process_model_description(
            tenant_id=resolved, process_model_identifier=process_model_identifier
        ),
        "group_id": group_id,
        "group_display_name": process_group_display_name(tenant_id=resolved, group_id=group_id),
        "status": status,
        **versioned.version_fields(resolved, process_model_identifier, status),
    }


def _sequence_flow_references(xml: str, target_namespace: str):
    """Resolve local QName references using each flow's in-scope namespaces."""
    scopes: list[dict[str, str]] = [{}]
    declarations: dict[str, str] = {}
    for event, node in SafeElementTree.iterparse(StringIO(xml), events=("start-ns", "start", "end")):
        if event == "start-ns":
            prefix, namespace = node
            declarations[prefix] = namespace
        elif event == "start":
            scope = {**scopes[-1], **declarations}
            declarations.clear()
            scopes.append(scope)
            if node.tag == BPMN + "sequenceFlow":
                references = []
                for name in ("sourceRef", "targetRef"):
                    raw = node.get(name) or ""
                    prefix, separator, local = raw.partition(":")
                    resolved = local if separator and scope.get(prefix) == target_namespace else raw
                    # Preserve literal IDs containing colons as well as local QNames.
                    references.append({raw, resolved})
                yield references
        else:
            scopes.pop()


def _reject_unsupported_constructs(xml: str, *, authoring: bool = True) -> Element:
    # Parse first so malformed input always has the same error contract, even
    # when its partial text also resembles an unsupported BPMN construct.
    try:
        root = SafeElementTree.fromstring(xml)
    except ParseError as exc:
        raise ApiError("invalid_process_model", "BPMN XML is malformed", 400) from exc

    # Authoring only: releases published before this rule keep starting.
    if authoring:
        for node in root.iter():
            name = node.tag.removeprefix(BPMN) if isinstance(node.tag, str) and node.tag.startswith(BPMN) else None
            if name in _MODELING_ONLY_CONSTRUCTS:
                category, hint = _MODELING_ONLY_CONSTRUCTS[name]
                element = f'{name} "{node.get("id")}"' if node.get("id") else name
                raise ApiError(
                    "unsupported_bpmn",
                    f"{category} are not supported: {element} is a modeling-only element that m8flow "
                    f"does not execute. {hint}",
                    400,
                )
        _validate_event_gateway_types(root)

    if next(root.iter(BPMN + "dataStore"), None) is not None or next(root.iter(BPMN + "dataStoreReference"), None) is not None:
        try:
            api.validate_data_store_bpmn(xml)
        except ValidationError as exc:
            raise ApiError("validation_error", str(exc), 400) from exc

    _validate_multi_instance_features(root)
    _validate_event_gateway_timers(xml, root)

    # Surface the core diagnostic before the generic event-subprocess and message checks.
    feature_tags = {BPMN + "compensateEventDefinition", BPMN + "cancelEventDefinition"}
    if any(
        element.tag in feature_tags
        or (element.tag.startswith(BPMN) and element.get("isForCompensation") in {"true", "1"})
        for element in root.iter()
        if isinstance(element.tag, str)
    ):
        validate = getattr(api, "validate_compensation_bpmn", None)
        if validate is None:
            raise ApiError("unsupported_bpmn", "The installed core does not support compensation or Cancel Events", 400)
        try:
            validate(xml)
        except ValidationError as exc:
            raise ApiError("unsupported_bpmn", str(exc), 400) from exc

    # Regular subprocesses are allowed. Event subprocesses need a trigger that
    # core can execute, including interrupting and non-interrupting signals.
    if not _event_subprocesses_supported(root):
        raise ApiError("unsupported_bpmn", _event_subprocess_support_message(), 400)

    correlation_constructs = {
        "correlationKey", "correlationProperty", "correlationSubscription",
        "correlationPropertyBinding", "correlationPropertyRetrievalExpression", "correlationPropertyRef",
    }
    unsupported = set(UNSUPPORTED_CONSTRUCTS) | {"messageEventDefinition"} | correlation_constructs
    supported_messages = set()
    receive_tasks = list(root.iter(BPMN + "receiveTask"))
    if receive_tasks and not _core_delivers_receive_task_messages():
        raise ApiError(
            "unsupported_bpmn", "The installed core does not support external Receive Task messages", 400,
        )
    if receive_tasks and collaboration_participants(xml):
        raise ApiError(
            "unsupported_bpmn", "External Receive Task messages require a single-process definition", 400,
        )
    has_correlation = any(next(root.iter(BPMN + name), None) is not None for name in correlation_constructs)
    correlation_capable = hasattr(api.CorrelateMessageCommand, "collaboration_correlation_key")
    if has_correlation and correlation_capable:
        try:
            api.validate_message_bpmn(xml)
        except ValidationError as exc:
            raise ApiError("unsupported_bpmn", str(exc), 400) from exc
        for name in correlation_constructs:
            supported_messages.update(root.iter(BPMN + name))
    if receive_tasks or next(root.iter(BPMN + "messageEventDefinition"), None) is not None:
        routes_new_catches = _core_delivers_boundary_and_event_subprocess_messages()
        participants = collaboration_participants(xml)
        if participants:
            process_ids = {participant["id"] for participant in participants}
            # Core supports a single message definition on a top-level event
            # of an executable participant, or on the start of a top-level
            # event subprocess. Core routes Message Flows only to these, so
            # the depth is intentional: catches inside any subprocess are not
            # collected and the scan below rejects them.
            for process in root.findall(BPMN + "process"):
                if process.get("id") not in process_ids:
                    continue
                event_subprocess_starts = [
                    start
                    for sub in process.findall(BPMN + "subProcess")
                    if routes_new_catches and _xml_boolean_is_true(sub.get("triggeredByEvent"))
                    for start in sub.findall(BPMN + "startEvent")
                ]
                for event in [*process, *event_subprocess_starts]:
                    if event.tag not in MESSAGE_EVENT_PARENTS or (
                        event.tag == BPMN + "boundaryEvent" and not routes_new_catches
                    ):
                        continue
                    definitions = [child for child in event if is_bpmn_event_definition(child.tag)]
                    if len(definitions) == 1 and definitions[0].tag == BPMN + "messageEventDefinition":
                        supported_messages.add(definitions[0])
        else:
            # Core handles collaboration events separately from externally
            # correlated catches; validate only ordinary models with this API.
            try:
                api.validate_message_bpmn(xml)
            except ValidationError as exc:
                raise ApiError("unsupported_bpmn", str(exc), 400) from exc
            # A core that cannot deliver to boundary or event subprocess
            # catches accepts only intermediate ones; the scan below rejects
            # the rest even if that core's validator lets them through.
            supported_messages.update(
                definition
                for parent in root.iter()
                if routes_new_catches or parent.tag == BPMN + "intermediateCatchEvent"
                for definition in parent.findall(BPMN + "messageEventDefinition")
            )
            # Ordinary models also work with the older external-only validator.
            for name in correlation_constructs:
                supported_messages.update(root.iter(BPMN + name))
    for element in root.iter():
        if isinstance(element.tag, str):
            construct = element.tag.rsplit("}", 1)[-1]
            if (
                construct in unsupported
                and element not in supported_messages
                and element.tag != BPMN + "compensateEventDefinition"
            ):
                raise ApiError("unsupported_bpmn", f"Unsupported BPMN construct: {construct}", 400)

    if correlation_capable and not has_correlation and collaboration_participants(xml):
        try:
            api.validate_message_bpmn(xml)
        except ValidationError as exc:
            raise ApiError("unsupported_bpmn", str(exc), 400) from exc

    return root


def _validate_event_gateway_types(root: Element) -> None:
    """Name the gateway type on save; core would refuse it only on publish."""
    for gateway in root.iter(BPMN + "eventBasedGateway"):
        if gateway.get("eventGatewayType") == "Parallel":
            kind = "a parallel"
        elif _xml_boolean_is_true(gateway.get("instantiate")):
            kind = "an instantiating"
        else:
            continue
        raise ApiError(
            "unsupported_bpmn",
            f"Event-based gateway {gateway.get('id')!r} is {kind} event-based gateway, which is not supported. "
            "Use an exclusive event-based gateway after a start event.",
            400,
        )


def _validate_event_gateway_timers(xml: str, root: Element) -> None:
    """Each gateway can schedule at most one timer catch branch."""
    if next(root.iter(BPMN + "eventBasedGateway"), None) is None:
        return
    references = dict(zip(
        root.iter(BPMN + "sequenceFlow"),
        _sequence_flow_references(xml, root.get("targetNamespace") or ""),
        strict=True,
    ))
    for scope in root.iter():
        gateways = scope.findall(BPMN + "eventBasedGateway")
        for gateway in gateways:
            targets = {
                target
                for flow in scope.findall(BPMN + "sequenceFlow")
                if gateway.get("id") in references[flow][0]
                for target in references[flow][1]
            }
            timers = [
                event for event in scope.findall(BPMN + "intermediateCatchEvent")
                if event.get("id") in targets and event.find(BPMN + "timerEventDefinition") is not None
            ]
            if len(timers) > 1:
                raise ApiError(
                    "unsupported_bpmn",
                    f"Event-based gateway {gateway.get('id')!r} supports at most one timer catch branch",
                    400,
                )


def _xml_boolean_is_true(value: str | None) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"true", "1"}


def _core_runs_parallel_completion_conditions() -> bool:
    """Whether the installed core can stop a parallel multi-instance loop early.

    m8flow-core added this together with iteration-local data and loop counters.
    ponytail: drop once the pin includes multi_instance_runtime.
    """
    return importlib.util.find_spec("m8flow_core.services.multi_instance_runtime") is not None


def _core_delivers_boundary_and_event_subprocess_messages() -> bool:
    """Whether the installed core delivers messages to boundary events and event subprocess starts.

    Older cores, up to and including the pinned 1.1.0b3, parse these catches but never route a
    message to them. A core without the ``message_registry`` module counts as an older one, so
    validation still answers with a BPMN error. Any other import failure is a broken install and
    propagates.
    ponytail: drop once the pin is the first core release with ``event_subprocess_subscription_id``.
    """
    try:
        from m8flow_core.services import message_registry
    except ImportError:
        return False
    return hasattr(message_registry, "event_subprocess_subscription_id")


def _core_delivers_receive_task_messages() -> bool:
    """Reject receives on older cores that parse them without registering waits."""
    try:
        from m8flow_core.services import message_runtime
    except ImportError:
        return False
    return hasattr(message_runtime, "MessageReceiveTaskParser")


def _validate_multi_instance_features(root) -> None:
    """Reject MI configurations whose behavior is unsafe or unsupported by the runtime."""
    for characteristics in root.iter():
        if not isinstance(characteristics.tag, str) or characteristics.tag.rsplit("}", 1)[-1] != (
            "multiInstanceLoopCharacteristics"
        ):
            continue

        children = {
            child.tag.rsplit("}", 1)[-1]: child
            for child in characteristics
            if isinstance(child.tag, str)
        }
        if (
            "completionCondition" in children
            and not _xml_boolean_is_true(characteristics.attrib.get("isSequential"))
            and not _core_runs_parallel_completion_conditions()
        ):
            raise ApiError(
                "unsupported_bpmn",
                "The installed core does not support completion conditions on parallel multi-instance activities",
                400,
            )

        input_reference = children.get("loopDataInputRef")
        input_reference_text = (
            input_reference.text.strip() if input_reference is not None and input_reference.text else ""
        )
        if input_reference is not None and not _BPMN_DATA_REFERENCE_RE.fullmatch(input_reference_text):
            raise ApiError(
                "unsupported_bpmn",
                "loopDataInputRef must be a collection variable identifier; empty references and expressions are not supported",
                400,
            )

        cardinality = children.get("loopCardinality")
        cardinality_text = cardinality.text.strip() if cardinality is not None and cardinality.text else ""
        if re.fullmatch(r"[+-]?\d+", cardinality_text) and int(cardinality_text) < 0:
            raise ApiError(
                "invalid_process_model",
                "Multi-instance loopCardinality must be zero or a positive integer",
                400,
            )

        output_reference = children.get("loopDataOutputRef")
        output_reference_text = (
            output_reference.text.strip()
            if output_reference is not None and output_reference.text
            else ""
        )
        has_output_reference = bool(output_reference_text)
        if output_reference is not None and not _BPMN_DATA_REFERENCE_RE.fullmatch(output_reference_text):
            raise ApiError(
                "invalid_process_model",
                "loopDataOutputRef must be a non-empty output collection variable identifier",
                400,
            )

        for item_tag in ("inputDataItem", "outputDataItem"):
            data_item = children.get(item_tag)
            if data_item is not None:
                item_id = data_item.attrib.get("id", "").strip()
                if not _BPMN_DATA_REFERENCE_RE.fullmatch(item_id):
                    raise ApiError(
                        "invalid_process_model",
                        f"Multi-instance {item_tag} must include a non-empty valid BPMN id",
                        400,
                    )

        has_output_item = "outputDataItem" in children
        if has_output_reference != has_output_item:
            raise ApiError(
                "invalid_process_model",
                "A multi-instance output mapping must define both loopDataOutputRef and outputDataItem",
                400,
            )


def _event_subprocesses_supported(root) -> bool:
    """True when every start event of every event subprocess has a trigger core runs."""
    for sub in root.iter():
        if _xml_local_name(sub.tag) != "subProcess" or not _xml_boolean_is_true(
            sub.get("triggeredByEvent")
        ):
            continue
        starts = [el for el in sub if _xml_local_name(el.tag) == "startEvent"]
        if not starts or not all(_event_subprocess_start_supported(start) for start in starts):
            return False
    return True


def _core_runs_event_subprocess_start_variants() -> bool:
    """Whether the installed core runs interrupting timer, conditional, Multiple and
    Parallel Multiple event subprocess starts.

    Older cores parse them but never fire them (or ignore isInterrupting on a timer).
    Core runs in this process, so the installed package is the runtime that executes
    the model: the check imports its runtime module and needs the entry point every
    workflow run calls. A core that cannot be imported or lacks it counts as an older
    one (ModuleNotFoundError is an ImportError).
    ponytail: drop once the pin includes event_subprocess_runtime.
    """
    try:
        # Loaded by name: the pinned core has no such module to import statically.
        runtime = importlib.import_module("m8flow_core.services.event_subprocess_runtime")
    except ImportError:
        return False
    return callable(getattr(runtime, "advance_event_subprocesses", None))


def _event_subprocess_support_message() -> str:
    message = ", message" if _core_delivers_boundary_and_event_subprocess_messages() else ""
    if _core_runs_event_subprocess_start_variants():
        return (
            f"Event subprocess starts must be error, escalation, signal{message}, timer or conditional, "
            "or a Multiple / Parallel Multiple of signals with at most one timer and one condition"
        )
    return f"Only error, escalation, signal{message} and non-interrupting timer event subprocesses are supported"


def _event_subprocess_start_supported(start) -> bool:
    """One error, escalation, signal, timer or conditional definition, or (core
    permitting) a Multiple / Parallel Multiple of signals, a timer and a condition."""
    definitions = [child for child in start if _xml_local_name(child.tag).endswith("EventDefinition")]
    kinds = [_xml_local_name(child.tag) for child in definitions]
    variants = _core_runs_event_subprocess_start_variants()
    if len(kinds) == 1 and kinds[0] == "signalEventDefinition":
        # Without a reference, core uses the start-event name as the signal name.
        return bool((definitions[0].get("signalRef") or "").strip()) or (
            definitions[0].get("signalRef") is None and bool((start.get("name") or "").strip())
        )
    if len(kinds) == 1 and kinds[0] in {"errorEventDefinition", "escalationEventDefinition"}:
        return True
    if len(kinds) == 1 and kinds[0] == "compensateEventDefinition":
        # The catalog delegates compensation placement and handler validation to core.
        return True
    if len(kinds) == 1 and kinds[0] == "messageEventDefinition":
        # Core validates message correlation or collaboration routing.
        return _core_delivers_boundary_and_event_subprocess_messages()
    if len(kinds) == 1 and kinds[0] == "timerEventDefinition":
        return variants or not _xml_boolean_is_true(start.get("isInterrupting", "true"))
    if not variants or not kinds:
        return False
    # Core matches a timer by name and a condition by kind, so one of each at most.
    return (
        set(kinds) <= {"signalEventDefinition", "timerEventDefinition", "conditionalEventDefinition"}
        and kinds.count("timerEventDefinition") <= 1
        and kinds.count("conditionalEventDefinition") <= 1
        and all(
            bool((definition.get("signalRef") or "").strip())
            for definition in definitions
            if _xml_local_name(definition.tag) == "signalEventDefinition"
        )
        and all(
            # The <condition> text itself: documentation or extension text must not
            # stand in for an empty condition, which Spiff parses as None.
            bool((definition.findtext(BPMN + "condition") or "").strip())
            for definition in definitions
            if _xml_local_name(definition.tag) == "conditionalEventDefinition"
        )
    )


def _tenant_models_root(tenant_id: str) -> Path:
    """Realpath'd tenant spec dir; 400 ``invalid_tenant`` when `tenant_id` would leave the spec base dir.

    A tenant dir that is a symlink to outside the base is refused by design. Predicates and
    readers (``is_process_*``, ``read_model_file``, ``list_model_files``) treat any escape as
    not-found. Tests: test_catalog_path_guard.py::test_tenant_id_cannot_leave_the_spec_base.
    """
    base = os.path.realpath(
        os.environ.get("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR")
        or "/tmp/m8flow-process-models"
    )
    root = os.path.realpath(os.path.join(base, tenant_id))
    # Two checks on purpose: the prefix test is the guard CodeQL's py/path-injection recognises;
    # _strictly_inside is the component-wise (commonpath) check. Both must pass.
    if not root.startswith(os.path.join(base, "")):
        raise ApiError("invalid_tenant", "Invalid tenant", 400)
    if not _strictly_inside(root, base):
        raise ApiError("invalid_tenant", "Invalid tenant", 400)
    return Path(root)


def _strictly_inside(child: str, parent: str) -> bool:
    """True when realpath'd `child` is a descendant of `parent` (never `parent` itself).

    commonpath compares whole components (``t1`` vs ``t1-evil``); it raises ValueError for
    different drives / mixed absolute-relative, which is treated as an escape. Both arguments
    come from realpath on the same base, so their spelling (incl. case) is consistent.
    """
    try:
        return child != parent and os.path.commonpath([parent, child]) == parent
    except ValueError:
        return False


def _resolved_inside_tenant(
    tenant_id: str, *parts: str, error_code: str, message: str
) -> Path:
    """Join `parts` under the tenant spec dir; 400 when the result is the root itself or escapes it.

    Every user-influenced catalog path goes through here. realpath follows symlinks, so a
    link out of the tenant root is rejected; containment is checked both as a prefix and
    component-wise (see _strictly_inside). Tests: tests/unit/m8flow_backend/test_catalog_path_guard.py.
    """
    root = str(_tenant_models_root(tenant_id))
    target = os.path.realpath(os.path.join(root, *parts))
    # Prefix check (recognised by CodeQL) plus component-wise check; see _tenant_models_root.
    if not target.startswith(os.path.join(root, "")):
        raise ApiError(error_code, message, 400)
    if not _strictly_inside(target, root):
        raise ApiError(error_code, message, 400)
    return Path(target)


def _tenant_json(tenant_id: str, *parts: str, error_code: str, message: str) -> dict[str, Any]:
    """read_json_file under the tenant root. A missing file reads as {}; an escaping path raises
    the caller's 400 (never silently treated as missing metadata)."""
    return read_json_file(_resolved_inside_tenant(tenant_id, *parts, error_code=error_code, message=message))


def _write_process_group_json(tenant_id: str, group_id: str, info: dict[str, Any]) -> None:
    path = _resolved_inside_tenant(tenant_id, group_id, "process_group.json", **_GROUP_PATH_ERROR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info, indent=2, sort_keys=True), encoding="utf-8")


def _model_file_path(tenant_id: str, path: str) -> Path:
    """Best-effort default disk path for a model's primary .bpmn file when the
    caller didn't pass an explicit file_name. Prefers process_model.json's
    primary_file_name (the real on-disk name for template-created models);
    falls back to {leaf-of-path}.bpmn only when no metadata exists yet, e.g.
    a genuinely new model created through the process-model API."""
    meta = _tenant_json(tenant_id, path, "process_model.json", **_MODEL_PATH_ERROR)
    primary = meta.get("primary_file_name")
    if isinstance(primary, str) and primary.strip():
        return _resolved_inside_tenant(tenant_id, path, primary.strip(), **_MODEL_PATH_ERROR)
    name = path.rstrip("/").split("/")[-1]
    return _resolved_inside_tenant(tenant_id, path, f"{name}.bpmn", **_MODEL_PATH_ERROR)


def _write_process_model_json(tenant_id: str, model_id: str, info: dict[str, Any]) -> None:
    """Persist the process_model.json fields this module already reads
    (display_name, description, primary_file_name, primary_process_id) --
    without this, callers wrote them onto `process_model_info` dicts that
    were never actually saved to disk, so every read back saw {}."""
    payload = {key: value for key, value in info.items() if key != "id" and value is not None}
    if not payload:
        return
    path = _resolved_inside_tenant(tenant_id, model_id, "process_model.json", **_MODEL_PATH_ERROR)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _best_effort_git_commit(file_path: Path, *, message: str) -> None:
    repo = file_path.parent
    try:
        subprocess.run(["git", "add", str(file_path)], cwd=repo, check=False, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", message],
            cwd=repo,
            check=False,
            capture_output=True,
        )
    except OSError:
        return
