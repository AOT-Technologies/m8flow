# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
from m8flow_core.models.work_item import WorkItemModel
from m8flow_backend.models.native import (
    TaskDraftDataModel,
    TaskInstructionsForEndUserModel,
    TypeaheadModel,
)
from m8flow_backend import catalog, workflow
from m8flow_backend.catalog import versions
from m8flow_backend.errors import ApiError

LOGGER = logging.getLogger(__name__)

# Serialized-spec extension property keys that carry the form supporting-file
# names (SpiffArena authoring convention). Read from
# WorkItemModel.json_metadata["task_definition_properties"]["extensions"];
# the value is a bare filename resolved via catalog.read_model_file. As a
# fallback we also scan any extension value ending in the matching suffix.
_SCHEMA_FILENAME_KEYS = ("formJsonSchemaFilename",)
_UI_SCHEMA_FILENAME_KEYS = ("formUiSchemaFilename",)
_SCHEMA_FILENAME_SUFFIX = "-schema.json"
_UI_SCHEMA_FILENAME_SUFFIX = "-uischema.json"

_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}

# Gateway typenames whose serialized spec carries branching conditions. These
# are SpiffWorkflow class names (typename == cls.__name__) persisted on
# TaskDefinitionModel.typename.
_GATEWAY_TYPENAMES = ("ExclusiveGateway", "InclusiveGateway")

# The single reserved decision variable an approval gateway branches on. A
# gateway condition is expected to be a simple string equality against it, in
# either operand order: `outcome == 'approve'` / `'approve' == outcome`.
_OUTCOME_CONDITION_RE = re.compile(
    r"""^\s*(?:"""
    r"""outcome\s*==\s*(['"])(?P<v1>.*?)\1"""
    r"""|(['"])(?P<v2>.*?)\3\s*==\s*outcome"""
    r""")\s*$"""
)


def render_instructions(template: str, context: dict[str, Any] | None = None) -> str:
    # Sandboxed: templates are tenant-authored. No autoescape: the designer renders
    # the result as React text (already escaped), so escaping here would double it.
    env = SandboxedEnvironment(autoescape=False)
    return env.from_string(template).render(**(context or {}))


def instructions_for_task(
    session: Session, *, tenant_id: str, work_item: WorkItemModel
) -> str | None:
    """Authored ``spiffworkflow:instructionsForEndUser`` rendered as a Jinja
    template over the task's data (same values the form is pre-filled with).
    Falls back to the raw text when rendering fails; None when not authored."""
    value = _form_extensions(work_item).get("instructionsForEndUser")
    text = (value.strip() or None) if isinstance(value, str) else None
    if text is None:
        return None
    context = _prior_submission_values(session, tenant_id=tenant_id, work_item=work_item)
    try:
        return render_instructions(text, context).strip() or None
    except Exception:  # bad template / runtime error must not 500 the detail page
        LOGGER.warning(
            "Could not render instructions for work_item_id=%s; returning raw text.",
            work_item.id,
            exc_info=True,
        )
        return text


def form_schema_for_task(
    session: Session, *, tenant_id: str, work_item: WorkItemModel
) -> dict[str, Any]:
    """Load a human task's form (schema + optional ui-schema + prior values).

    - schema / ui-schema filenames come from the serialized spec extensions on
      the human-task row (``form_file_name`` is always None in core, so it is
      never consulted). Content is loaded from the model's supporting files via
      the ``catalog`` module.
    - values are the task's own prior submission
      (``WorkItemModel.task_guid -> TaskModel.json_data_hash ->
      JsonDataModel.data``), tenant-scoped.

    Tolerant by design: missing extensions/filename -> empty schema; missing
    ui-schema file -> ``ui_schema`` None; missing/None json_data -> ``{}``.
    """
    schema, ui_schema = _load_form_files(tenant_id=tenant_id, work_item=work_item)
    values = _prior_submission_values(session, tenant_id=tenant_id, work_item=work_item)
    return {"schema": schema, "ui_schema": ui_schema, "values": values}


def missing_required_fields(
    *, tenant_id: str, work_item: WorkItemModel, payload: dict[str, Any]
) -> list[str]:
    """Required form fields absent/None/"" in ``payload`` (mirrors the designer's
    ``validateSchemaForm``: only ``required`` keys that are schema properties)."""
    schema, _ = _load_form_files(tenant_id=tenant_id, work_item=work_item)
    props = schema.get("properties") or {}
    return [
        key
        for key in schema.get("required") or []
        if key in props and payload.get(key) in (None, "")
    ]


def outcomes_for_task(
    session: Session, *, tenant_id: str, work_item_id: int
) -> list[dict[str, str]]:
    """Derive the outcome buttons ``[{"value", "label"}]`` for a user task.

    Finds the exclusive/inclusive gateway immediately following the task (via
    the serialized spec ``outputs`` -> gateway ``TaskDefinitionModel``), reads
    its ``cond_task_specs`` + ``default_task_spec``, and parses the process's
    ``source_bpmn_xml`` sequence flows for the human-readable button labels
    (flow ``name``). Each conditional flow's value is the string literal from
    an ``outcome == '<value>'`` equality (the reserved decision variable is
    ``outcome``).

    Best-effort, never raises for a modeling problem: no gateway or a single
    outgoing flow (linear task) -> ``[]`` (frontend renders one generic
    Submit); a gateway condition that is not a simple ``outcome == '...'``
    equality is skipped with a logged warning.
    """
    work_item = session.get(WorkItemModel, work_item_id)
    if work_item is None or work_item.m8f_tenant_id != tenant_id:
        return []

    props = _task_definition_properties(work_item)
    outputs = [str(o) for o in (props.get("outputs") or [])]
    if not outputs:
        return []

    from m8flow_core.models.process_instance import ProcessInstanceModel

    instance = session.get(ProcessInstanceModel, work_item.process_instance_id)
    if (
        instance is None
        or instance.m8f_tenant_id != tenant_id
        or instance.bpmn_process_definition_id is None
    ):
        return []
    definition_id = instance.bpmn_process_definition_id

    from m8flow_core.models.task_definition import TaskDefinitionModel

    gateway = session.scalars(
        select(TaskDefinitionModel).where(
            TaskDefinitionModel.m8f_tenant_id == tenant_id,
            TaskDefinitionModel.bpmn_process_definition_id == definition_id,
            TaskDefinitionModel.bpmn_identifier.in_(outputs),
            TaskDefinitionModel.typename.in_(_GATEWAY_TYPENAMES),
        )
    ).first()
    if gateway is None:
        return []

    gw_props = gateway.properties_json or {}
    gateway_bpmn_id = gw_props.get("bpmn_id") or gateway.bpmn_identifier

    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    definition = session.get(BpmnProcessDefinitionModel, definition_id)
    source_xml = None
    if definition is not None and definition.m8f_tenant_id == tenant_id:
        source_xml = definition.source_bpmn_xml
    flows = _gateway_sequence_flows(source_xml, gateway_bpmn_id)

    # Linear-ish gateway (0/1 outgoing flow): no real choice to present.
    if len(flows) <= 1:
        return []

    flow_by_target = {flow["target"]: flow for flow in flows if flow.get("target")}
    task_names = _task_name_map(session, tenant_id=tenant_id, definition_id=definition_id)

    outcomes: list[dict[str, str]] = []
    emitted_task_specs: set[str] = set()
    unsupported_condition = False
    for entry in gw_props.get("cond_task_specs") or []:
        if not isinstance(entry, dict):
            continue
        task_spec = entry.get("task_spec")
        if not isinstance(task_spec, str) or task_spec in emitted_task_specs:
            continue
        condition = entry.get("condition")
        flow = flow_by_target.get(task_spec)
        if condition is None:
            if task_spec == gw_props.get("default_task_spec"):
                # Defer the default branch until all conditions have been
                # checked. It must not be exposed if another branch requires
                # form data that the generic outcome submission cannot supply.
                continue
            # A conditional gateway may list its default branch here with a
            # null condition; treat it like the default flow.
            value = _default_flow_value(flow, task_spec)
            label = _flow_label(flow, task_spec, task_names) or value
            outcomes.append({"value": value, "label": label})
            emitted_task_specs.add(task_spec)
            continue
        value = _parse_outcome_literal(condition)
        if value is None:
            unsupported_condition = True
            LOGGER.warning(
                "Gateway %r condition %r is not a simple `outcome == '...'` equality; "
                "skipping this outcome (button set is best-effort).",
                gateway_bpmn_id,
                condition,
            )
            continue
        label = _flow_label(flow, task_spec, task_names) or value
        outcomes.append({"value": value, "label": label})
        emitted_task_specs.add(task_spec)

    default_task_spec = gw_props.get("default_task_spec")
    # A gateway driven by a form field (for example, ``decision ==
    # 'Approved'``) must be submitted through the form itself. The generic
    # outcome buttons only populate the reserved top-level ``outcome`` value,
    # so exposing the default branch as a button would present an incomplete
    # and misleading choice to the user.
    if default_task_spec and unsupported_condition:
        # Keep any safely parsed choices. The default branch cannot be exposed
        # as a generic outcome while another branch requires form data, but an
        # unsupported condition must not hide valid choices from other flows.
        return outcomes
    if default_task_spec and default_task_spec not in emitted_task_specs:
        flow = flow_by_target.get(default_task_spec)
        value = _default_flow_value(flow, default_task_spec)
        label = _flow_label(flow, default_task_spec, task_names) or value
        outcomes.append({"value": value, "label": label})

    return outcomes


def display_task(session: Session, *, tenant_id: str, work_item_id: int) -> dict[str, Any]:
    task = session.get(WorkItemModel, work_item_id)
    if task is None:
        return {}
    metadata = session.scalars(
        select(ProcessInstanceMetadataModel).where(
            ProcessInstanceMetadataModel.process_instance_id == task.process_instance_id,
            ProcessInstanceMetadataModel.m8f_tenant_id == tenant_id,
        )
    ).all()
    form = form_schema_for_task(session, tenant_id=tenant_id, work_item=task)
    return {
        "id": task.id,
        "task_title": task.task_title or task.task_name,
        "task_name": task.task_name,
        "status": task.task_status,
        "form_schema": form["schema"],
        "form": form,
        "metadata": {row.key: row.value for row in metadata},
    }


def save_draft(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_guid: str,
    saved_form_data: dict[str, Any],
) -> TaskDraftDataModel:
    row = session.scalars(
        select(TaskDraftDataModel).where(
            TaskDraftDataModel.process_instance_id == process_instance_id,
            TaskDraftDataModel.task_guid == task_guid,
            TaskDraftDataModel.m8f_tenant_id == tenant_id,
        )
    ).first()
    payload = json.dumps(saved_form_data)
    if row is None:
        row = TaskDraftDataModel(
            process_instance_id=process_instance_id,
            task_guid=task_guid,
            saved_form_data=payload,
            m8f_tenant_id=tenant_id,
        )
        session.add(row)
    else:
        row.saved_form_data = payload
    return row


def typeahead_lookup(session: Session, *, tenant_id: str, category: str, search_term: str) -> list[str]:
    rows = session.scalars(
        select(TypeaheadModel).where(
            TypeaheadModel.m8f_tenant_id == tenant_id,
            TypeaheadModel.category == category,
            TypeaheadModel.search_term.ilike(f"%{search_term}%"),
        )
    ).all()
    return [row.result for row in rows]


def store_end_user_instructions(
    session: Session, *, tenant_id: str, process_instance_id: int, instruction: str
) -> TaskInstructionsForEndUserModel:
    row = TaskInstructionsForEndUserModel(
        process_instance_id=process_instance_id,
        instruction=instruction,
        m8f_tenant_id=tenant_id,
    )
    session.add(row)
    return row


def submit_external_form(
    session: Session,
    *,
    tenant_id: str,
    work_item_id: int,
    user_id: int,
    task_payload: dict[str, Any] | None,
    require_fields: bool = False,
) -> workflow.TaskCompletionResult:
    work_item = workflow.claim(
        session,
        tenant_id=tenant_id,
        work_item_id=work_item_id,
        user_id=user_id,
    )
    # After claim, so unassigned / completed tasks get claim's 403/404/409 and never
    # learn the form's field names. A 400 here rolls the claim back with the request.
    if require_fields:
        return submit_claimed_form(
            session, work_item=work_item, user_id=user_id, task_payload=task_payload
        )
    return workflow.complete(
        session,
        tenant_id=tenant_id,
        work_item_id=work_item_id,
        user_id=user_id,
        task_payload=task_payload,
    )


def submit_claimed_form(
    session: Session, *, work_item: WorkItemModel, user_id: int, task_payload: dict[str, Any] | None
) -> workflow.TaskCompletionResult:
    tenant_id = work_item.m8f_tenant_id
    missing = missing_required_fields(
        tenant_id=tenant_id, work_item=work_item, payload=task_payload or {}
    )
    if missing:
        raise ApiError(
            "missing_required_fields", f"Missing required form fields: {', '.join(missing)}", 400,
        )
    return workflow.complete(
        session, tenant_id=tenant_id, work_item_id=work_item.id,
        user_id=user_id, task_payload=task_payload,
    )


# ---------------------------------------------------------------------------
# Form-loading internals
# ---------------------------------------------------------------------------


def _task_definition_properties(work_item: WorkItemModel) -> dict[str, Any]:
    task_model = work_item.task_model
    if task_model is None:
        if work_item.task_guid:
            LOGGER.warning(
                "Task form metadata missing task model: tenant=%s process_instance_id=%s task_guid=%s",
                work_item.m8f_tenant_id,
                work_item.process_instance_id,
                work_item.task_guid,
            )
        return {}

    task_definition = task_model.task_definition
    if task_definition is None:
        LOGGER.warning(
            "Task form metadata missing task definition: tenant=%s process_instance_id=%s task_guid=%s",
            work_item.m8f_tenant_id,
            work_item.process_instance_id,
            work_item.task_guid,
        )
        return {}

    props = task_definition.properties_json
    if not isinstance(props, dict):
        LOGGER.warning(
            "Task form metadata has invalid properties: tenant=%s process_instance_id=%s task_guid=%s",
            work_item.m8f_tenant_id,
            work_item.process_instance_id,
            work_item.task_guid,
        )
        return {}
    return props


def _form_extensions(work_item: WorkItemModel) -> dict[str, Any]:
    extensions = _task_definition_properties(work_item).get("extensions")
    return extensions if isinstance(extensions, dict) else {}


def _extension_filename(
    extensions: dict[str, Any], keys: tuple[str, ...], suffix: str
) -> str | None:
    """Resolve a supporting-file name from the spec extensions.

    Spiff puts ``spiffworkflow:properties`` under ``extensions["properties"]``
    and other custom extension elements at ``extensions[<localName>]``, so both
    scopes are searched: first the known property keys, then any value ending
    in ``suffix`` as a convention fallback.
    """
    scopes = [extensions]
    props = extensions.get("properties")
    if isinstance(props, dict):
        scopes.append(props)
    for scope in scopes:
        for key in keys:
            value = scope.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for scope in scopes:
        for value in scope.values():
            if isinstance(value, str) and value.endswith(suffix):
                return value
    return None


def _load_json_supporting_file(
    *, tenant_id: str, process_model_identifier: str, file_name: str | None,
    release_contents: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not file_name:
        return None
    if release_contents is not None:
        raw = versions.read_file(release_contents, file_name)
    else:
        raw = catalog.read_model_file(
            tenant_id=tenant_id,
            process_model_identifier=process_model_identifier,
            file_name=file_name,
        )
    if raw is None:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
    except (ValueError, UnicodeDecodeError):
        LOGGER.warning(
            "Form supporting file %r for model %r is not valid JSON; ignoring.",
            file_name,
            process_model_identifier,
        )
        return None
    return parsed if isinstance(parsed, dict) else None


def _load_form_files(
    *, tenant_id: str, work_item: WorkItemModel
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    extensions = _form_extensions(work_item)
    model_id = work_item.bpmn_process_identifier
    release_contents = None
    session = object_session(work_item)
    instance = work_item.process_instance
    if session is not None and instance is not None and model_id and instance.m8f_tenant_id == tenant_id:
        release = None
        if instance.bpmn_version_control_type == "m8flow_release":
            release = versions.release_by_reference(
                session, tenant_id, model_id, instance.bpmn_version_control_identifier,
            )
            # Keep a missing pinned file from falling through to the draft.
            release_contents = versions.snapshot({})
        else:
            model = versions.state(session, tenant_id, model_id)
            if model is not None:
                release = versions.release(session, model, 1)
        definition = work_item.task_model.task_definition if work_item.task_model is not None else None
        if definition is not None:
            process_id, separator, _ = definition.bpmn_identifier.partition("::")
            if separator:
                pinned = workflow.called_release_file(
                    session, tenant_id=tenant_id, instance_id=instance.id, process_id=process_id,
                )
                if pinned is not None:
                    release, child_file = pinned
                    model_id = release.model_id
                    # Core shares task definitions between starts of the same
                    # parent release. A later run can write a newer child's
                    # task metadata there, so read the filenames from the
                    # actual child BPMN this instance resolved.
                    extensions = _released_task_extensions(
                        versions.read_file(release.contents, child_file), definition.bpmn_identifier.split("::", 1)[1],
                    )
        if release is not None:
            release_contents = release.contents
    schema_name = _extension_filename(extensions, _SCHEMA_FILENAME_KEYS, _SCHEMA_FILENAME_SUFFIX)
    ui_name = _extension_filename(extensions, _UI_SCHEMA_FILENAME_KEYS, _UI_SCHEMA_FILENAME_SUFFIX)
    schema = _load_json_supporting_file(
        tenant_id=tenant_id, process_model_identifier=model_id, file_name=schema_name,
        release_contents=release_contents,
    )
    ui_schema = _load_json_supporting_file(
        tenant_id=tenant_id, process_model_identifier=model_id, file_name=ui_name,
        release_contents=release_contents,
    )
    if schema is None:
        schema = dict(_EMPTY_SCHEMA)
    return schema, ui_schema


def _released_task_extensions(bpmn: bytes | None, task_id: str) -> dict[str, str]:
    if bpmn is None:
        return {}
    try:
        root = SafeElementTree.fromstring(bpmn)
    except (ET.ParseError, DefusedXmlException):
        return {}
    task = next((element for element in root.iter() if element.get("id") == task_id), None)
    if task is None:
        return {}
    result = {}
    for extension in task:
        if extension.tag.rsplit("}", 1)[-1] != "extensionElements":
            continue
        for element in extension.iter():
            name = element.get("name") or element.tag.rsplit("}", 1)[-1]
            value = element.get("value") or (element.text or "").strip()
            if value:
                result[name] = value
    return result


def _prior_submission_values(
    session: Session, *, tenant_id: str, work_item: WorkItemModel
) -> dict[str, Any]:
    if not work_item.task_guid:
        return {}

    # A task's own json_data is the serialized SpiffWorkflow task's `data`, which is
    # empty until that task executes -- so for a READY task (exactly when a form is
    # being rendered) it is usually `{}`, and even when set it may hold only part of
    # the task's scope. The accumulated process variables live one level up, on the
    # instance's bpmn_process, so always start from those: a reviewer sees what
    # earlier steps submitted.
    task_data = workflow._task_data(session, tenant_id=tenant_id, task_guid=work_item.task_guid)
    process_data = workflow._process_data(
        session, tenant_id=tenant_id, process_instance_id=work_item.process_instance_id
    )
    # The task's own scope wins: a multi-instance iteration's input item
    # and loop counters exist only there, and process variables can still hold a
    # value an earlier form posted back after a later step changed it. Process
    # variables fill in whatever the scope lacks.
    from m8flow_core.models.process_instance import ProcessInstanceModel

    instance = session.get(ProcessInstanceModel, work_item.process_instance_id)
    scope = (
        workflow._task_data_from_workflow_state(instance, work_item.task_guid)
        if instance is not None and instance.m8f_tenant_id == tenant_id
        else {}
    )
    return {
        **process_data,
        **{key: value for key, value in scope.items() if key not in workflow._ENGINE_DATA_KEYS},
        **task_data,
    }


# ---------------------------------------------------------------------------
# Outcome-derivation internals
# ---------------------------------------------------------------------------


def _task_name_map(
    session: Session, *, tenant_id: str, definition_id: int
) -> dict[str, str]:
    """bpmn_identifier -> bpmn_name for the definition's task specs (label
    fallback when a sequence flow has no authored name)."""
    from m8flow_core.models.task_definition import TaskDefinitionModel

    rows = session.execute(
        select(TaskDefinitionModel.bpmn_identifier, TaskDefinitionModel.bpmn_name).where(
            TaskDefinitionModel.m8f_tenant_id == tenant_id,
            TaskDefinitionModel.bpmn_process_definition_id == definition_id,
        )
    ).all()
    return {ident: name for ident, name in rows if name}


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _gateway_sequence_flows(source_xml: str | None, gateway_bpmn_id: str | None) -> list[dict[str, Any]]:
    """Outgoing ``<bpmn:sequenceFlow>`` elements of one gateway, namespace-agnostic.

    Returns ``[{"id", "name", "target"}]``; ``name`` is None when unauthored.
    """
    flows: list[dict[str, Any]] = []
    if not source_xml or not gateway_bpmn_id:
        return flows
    try:
        root = ET.fromstring(source_xml)
    except ET.ParseError:
        LOGGER.warning("Could not parse source_bpmn_xml while deriving outcomes.", exc_info=True)
        return flows
    for element in root.iter():
        if _localname(element.tag) != "sequenceFlow":
            continue
        if element.get("sourceRef") != gateway_bpmn_id:
            continue
        name = (element.get("name") or "").strip()
        flows.append(
            {
                "id": element.get("id"),
                "name": name or None,
                "target": element.get("targetRef"),
            }
        )
    return flows


def _flow_label(
    flow: dict[str, Any] | None, task_spec: Any, task_names: dict[str, str]
) -> str | None:
    """Button label: authored flow name, else target task name, else None
    (caller falls back to the outcome value)."""
    if flow and flow.get("name"):
        return flow["name"]
    if isinstance(task_spec, str):
        target_name = task_names.get(task_spec)
        if target_name:
            return target_name
    return None


def _default_flow_value(flow: dict[str, Any] | None, task_spec: Any) -> str:
    if flow and flow.get("name"):
        return flow["name"]
    if flow and flow.get("id"):
        return flow["id"]
    return str(task_spec)


def _parse_outcome_literal(condition: Any) -> str | None:
    if not isinstance(condition, str):
        return None
    match = _OUTCOME_CONDITION_RE.match(condition)
    if match is None:
        return None
    return match.group("v1") if match.group("v1") is not None else match.group("v2")
