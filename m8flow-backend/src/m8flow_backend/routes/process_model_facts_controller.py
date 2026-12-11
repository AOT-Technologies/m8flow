# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Process model facts: values that conditional start events watch."""

from __future__ import annotations

from flask import g, request

from m8flow_backend import catalog, workflow
from m8flow_backend.auth import require_catalog_write_tenant_id, require_current_user, require_tenant_id
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.catalog import process_model_identifier_from_path_param
from m8flow_backend.errors import ApiError
from m8flow_backend.helpers.response_helper import handle_api_errors, success_response


def _model(modified_process_model_identifier: str, tenant_id: str) -> str:
    model_id = process_model_identifier_from_path_param(modified_process_model_identifier)
    if not catalog.model_exists(tenant_id=tenant_id, process_model_identifier=model_id):
        raise ApiError("not_found", "Process model not found", 404)
    return model_id


def _model_uri(modified_process_model_identifier: str, **_kwargs) -> str:
    # Reads authorize like the model itself; its sub-paths have no grants of their own.
    return f"/process-models/{modified_process_model_identifier}"


def _time(value):
    return value.isoformat() if value is not None else None


def _fact(row) -> dict:
    return {"key": row.fact_key or None, "name": row.name, "value": row.value_json,
            "updatedAt": _time(row.updated_at), "updatedBy": row.updated_by}


def _source(row) -> dict:
    return {
        "name": row.name, "connector": row.connector, "parameters": row.parameters_json,
        "itemsPath": row.items_path, "keyPath": row.key_path, "valuePath": row.value_path,
        "intervalSeconds": row.interval_seconds, "enabled": row.enabled,
        "failureCount": row.failure_count, "lastRunAt": _time(row.last_run_at),
        "lastSuccessAt": _time(row.last_success_at), "lastError": row.last_error,
    }


@handle_api_errors
# Writing facts can start instances, so it needs the same grant as a start.
@require_permission(uri="/process-instances", forbidden_message="Not permitted to write facts for this process model")
def write_facts(modified_process_model_identifier: str, body: dict):
    user = require_current_user()
    tenant_id = require_tenant_id(user)
    result = workflow.write_process_model_facts(
        g.db_session,
        tenant_id=tenant_id,
        user_id=user.id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
        values=body["facts"],
        key=body.get("key"),
        delivery_id=body.get("deliveryId"),
    )
    return success_response(
        {"changed": result.changed, "starts": result.starts, "replayed": result.replayed}, 200
    )


@handle_api_errors
@require_permission(uri=_model_uri, on_deny="404", forbidden_message="Process model not found")
def list_facts(modified_process_model_identifier: str):
    tenant_id = require_tenant_id(require_current_user())
    rows = workflow.list_process_model_facts(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
        key=request.args.get("key"),
    )
    return success_response([_fact(row) for row in rows], 200)


@handle_api_errors
@require_permission(uri=_model_uri, on_deny="404", forbidden_message="Process model not found")
def list_fact_log(modified_process_model_identifier: str):
    tenant_id = require_tenant_id(require_current_user())
    rows = workflow.list_process_model_fact_log(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
        key=request.args.get("key"),
        limit=request.args.get("limit", 50, type=int),
        offset=request.args.get("offset", 0, type=int),
    )
    return success_response([
        {"key": row.fact_key or None, "changes": row.changes_json, "source": row.source,
         "sourceRef": row.source_ref, "deliveryId": row.delivery_id, "starts": row.outcome_json,
         "recordedAt": _time(row.recorded_at)}
        for row in rows
    ], 200)


@handle_api_errors
@require_permission(uri=_model_uri, on_deny="404", forbidden_message="Process model not found")
def list_conditional_starts(modified_process_model_identifier: str):
    tenant_id = require_tenant_id(require_current_user())
    items = workflow.list_conditional_starts(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
    )
    return success_response([
        {
            "bpmnProcessId": item["start"].bpmn_process_id,
            "startEventId": item["start"].start_event_id,
            "condition": item["start"].condition_expression,
            "facts": item["start"].fact_names,
            "keyName": item["start"].key_name,
            "singleActive": item["start"].single_active,
            "holdForSeconds": item["start"].hold_for_seconds,
            "keys": [
                {"key": state.fact_key or None, "lastResult": state.last_result,
                 "trueSince": _time(state.true_since), "lastFiredAt": _time(state.last_fired_at),
                 "lastProcessInstanceId": state.last_process_instance_id, "lastError": state.last_error,
                 "evaluatedAt": _time(state.evaluated_at)}
                for state in item["states"]
            ],
        }
        for item in items
    ], 200)


@handle_api_errors
@require_permission(uri=_model_uri, on_deny="404", forbidden_message="Process model not found")
def list_fact_sources(modified_process_model_identifier: str):
    tenant_id = require_tenant_id(require_current_user())
    rows = workflow.list_fact_sources(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
    )
    return success_response([_source(row) for row in rows], 200)


@handle_api_errors
@require_permission(uri="/process-models", forbidden_message="Not permitted to change this process model")
def save_fact_source(modified_process_model_identifier: str, name: str, body: dict):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    row = workflow.save_fact_source(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
        name=name,
        connector=body["connector"],
        parameters=body.get("parameters") or {},
        value_path=body["valuePath"],
        interval_seconds=body["intervalSeconds"],
        items_path=body.get("itemsPath"),
        key_path=body.get("keyPath"),
        enabled=body.get("enabled", True),
    )
    return success_response(_source(row), 200)


@handle_api_errors
@require_permission(uri="/process-models", forbidden_message="Not permitted to change this process model")
def delete_fact_source(modified_process_model_identifier: str, name: str):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    workflow.delete_fact_source(
        g.db_session,
        tenant_id=tenant_id,
        process_model_identifier=_model(modified_process_model_identifier, tenant_id),
        name=name,
    )
    return success_response({"deleted": name}, 200)
