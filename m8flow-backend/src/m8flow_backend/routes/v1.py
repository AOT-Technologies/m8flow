# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from flask import Flask, g, jsonify, request

from m8flow_backend.api_versions import (
    DEFAULT_API_VERSION_PREFIX,
    api_version_prefix_for_path,
)
from m8flow_backend import catalog, human_task, identity, secrets, workflow
from m8flow_backend.auth import (
    clear_dead_auth_realm_cookie,
    encode_auth_token,
    on_login_or_token_enrichment,
    require_current_user,
    set_selected_tenant_cookie,
)
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.errors import ApiError
from m8flow_backend.helpers.business_key import business_key_from_request
from m8flow_backend.routes.capabilities_controller import permissions_check
from m8flow_backend.routes import login_controller
from m8flow_backend.routes.task_review_controller import require_task_candidate
from m8flow_backend.config import is_unit_testing_environment
from m8flow_backend.auth import (
    SELECTED_TENANT_COOKIE_NAME,
    is_super_admin_request,
    require_tenant_id,
    resolve_read_tenant_id,
)
from m8flow_backend.observability.health import get_healthy_response, get_ready_response
from m8flow_core.models.work_item import WorkItemModel


def _v1_route(path: str) -> str:
    """Build a V1 Flask route from a version-neutral route suffix."""
    return f"{DEFAULT_API_VERSION_PREFIX}/{path.lstrip('/')}"


def register_v1_routes(app: Flask) -> None:
    @app.get(_v1_route("ping"))
    @app.get(_v1_route("healthy"))
    def liveness():
        payload, code = get_healthy_response()
        return jsonify(payload), code

    @app.get(_v1_route("status"))
    @app.get(_v1_route("readyz"))
    def readiness():
        payload, code = get_ready_response()
        api_version = api_version_prefix_for_path(request.path).removeprefix("/v")
        return jsonify({**payload, "api_version": api_version}), code

    app.post(_v1_route("permissions-check"))(permissions_check)

    @app.get(_v1_route("extensions"))
    @require_permission(on_deny="empty", empty_response=[])
    def list_extensions():
        """Keep the core frontend bootstrap compatible when no extensions exist."""
        return jsonify([])

    @app.get(_v1_route("onboarding"))
    @require_permission(forbidden_message="Not allowed to read onboarding")
    def onboarding():
        user = require_current_user()
        tenant_id = request.cookies.get(SELECTED_TENANT_COOKIE_NAME) or getattr(g, "m8flow_tenant_id", None)
        # The core Home page reads instructions.length on any non-empty result.
        # This host has no onboarding instructions; retain the identity fields
        # used by existing clients while satisfying that frontend contract.
        return jsonify({"ok": True, "username": user.username, "tenant_id": tenant_id, "instructions": ""})

    @app.get(_v1_route("tasks"))
    @require_permission(forbidden_message="Not allowed to list tasks")
    def list_tasks():
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        if is_super_admin_request():
            tasks = workflow.list_pending_tasks_for_super_admin(session)
        else:
            tasks = workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user.id)
        return jsonify(
            [
                {
                    "id": task.id,
                    "task_name": task.task_name,
                    "task_title": task.task_title,
                    "process_instance_id": task.process_instance_id,
                }
                for task in tasks
            ]
        )

    @app.put(_v1_route("tasks/<int:work_item_id>/claim"))
    @require_permission(uri="/tasks/{work_item_id}/claim", forbidden_message="Not allowed to claim this task")
    def claim_task(work_item_id: int):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        task = workflow.claim(session, tenant_id=tenant_id, work_item_id=work_item_id, user_id=user.id)
        return jsonify({"id": task.id, "actual_owner_id": task.actual_owner_id})

    @app.post(_v1_route("tasks/<int:work_item_id>/complete"))
    @require_permission(uri="/tasks/{work_item_id}/complete", forbidden_message="Not allowed to complete this task")
    def complete_task(work_item_id: int):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        payload = request.get_json(silent=True) or {}
        result = workflow.complete(
            session,
            tenant_id=tenant_id,
            work_item_id=work_item_id,
            user_id=user.id,
            task_payload=payload,
        )
        return jsonify({"process_instance_id": result.process_instance_id, "status": result.status})

    @app.get(_v1_route("tasks/<int:work_item_id>"))
    @require_permission(uri="/tasks/{work_item_id}", on_deny="404", forbidden_message="Task not found")
    def get_task(work_item_id: int):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        task = session.get(WorkItemModel, work_item_id)
        if task is None or task.m8f_tenant_id != tenant_id:
            raise ApiError("not_found", "Task not found", 404)
        require_task_candidate(session, user, task)
        return jsonify(human_task.display_task(session, tenant_id=tenant_id, work_item_id=work_item_id))

    @app.post(_v1_route("process-models"))
    @require_permission(forbidden_message="Not allowed to save process models")
    def save_process_model():
        from m8flow_backend.catalog import versioned, versions

        session = g.db_session
        tenant_id = require_tenant_id(require_current_user())
        body = request.get_json(force=True)
        model_id = body["path"]
        versions.lock_tenant(session, tenant_id)
        if catalog.model_exists(tenant_id=tenant_id, process_model_identifier=model_id, session=session):
            model = versioned.for_write(session, tenant_id, model_id)
            file_name = versions.primary_bpmn(model.working, model_id)
            if file_name is None:
                raise ApiError("invalid_process_model", "Select a primary BPMN file.", 400)
            versioned.write_file(model, file_name, body["xml"].encode("utf-8"))
        else:
            leaf = model_id.rsplit("/", 1)[-1]
            file_name = f"{leaf}.bpmn"
            versioned.create(
                session, tenant_id, model_id, files={file_name: body["xml"].encode("utf-8")},
                name=leaf, primary=file_name,
            )
        session.commit()
        return jsonify({"ok": True}), 201

    @app.get(_v1_route("process-models"))
    @require_permission(on_deny="empty", empty_response=[])
    def list_process_models():
        user = require_current_user()
        tenant_id = require_tenant_id(user)
        group = request.args.get("group")
        return jsonify(catalog.list_models(group, tenant_id=tenant_id))

    @app.post(_v1_route("process-instances"))
    @require_permission(forbidden_message="Not allowed to start process")
    def start_process():
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        body = request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            raise ApiError("validation_error", "Request body must be a JSON object.", 400)
        process_model_identifier = body.get("process_model_identifier")
        if not isinstance(process_model_identifier, str) or not process_model_identifier.strip():
            raise ApiError("validation_error", "process_model_identifier must be a nonblank string.", 400)

        instance = workflow.start(
            session,
            tenant_id=tenant_id,
            user_id=user.id,
            process_model_identifier=process_model_identifier,
            submission_metadata=workflow.start_variables(body.get("variables")),
            bpmn_process_id=body.get("bpmn_process_id"),
            collaboration_correlation_key=body.get("collaboration_correlation_key"),
            business_key=business_key_from_request(body),
        )
        response = {"id": instance.id, "status": instance.status}
        if (key := getattr(instance, "collaboration_correlation_key", None)) is not None:
            response["collaboration_correlation_key"] = key
        if instance.business_key is not None:
            response["businessKey"] = instance.business_key
        return jsonify(response), 201

    @app.get(_v1_route("process-instances"))
    @require_permission(on_deny="empty", empty_response=[])
    def list_instances():
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        if is_super_admin_request():
            rows = workflow.list_instances_for_super_admin(session)
        else:
            rows = workflow.list_instances(session, tenant_id=tenant_id)
        return jsonify([{"id": row.id, "status": row.status, "businessKey": row.business_key} for row in rows])

    @app.get(_v1_route("secrets"))
    @require_permission(
        on_deny="empty",
        empty_response=secrets.EMPTY_SECRET_LIST,
        group_fallback=False,
    )
    def list_secrets():
        user = require_current_user()
        session = g.db_session
        tenant_id = resolve_read_tenant_id(user)
        try:
            page = max(1, int(request.args.get("page", 1)))
            per_page = max(1, min(int(request.args.get("per_page", 100)), 100))
        except (TypeError, ValueError):
            page, per_page = 1, 100
        listed = secrets.list_secrets(session, tenant_id=tenant_id, page=page, per_page=per_page)
        return jsonify(secrets.serialize_secret_list(session, listed))

    @app.post(_v1_route("secrets"))
    @require_permission(forbidden_message="Not allowed to manage secrets", group_fallback=False)
    def create_secret():
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        body = request.get_json(force=True) or {}
        if "key" not in body or "value" not in body:
            raise ApiError("validation_error", "key and value are required", 400)
        record = secrets.add_secret(
            session,
            tenant_id=tenant_id,
            key=str(body.get("key") or ""),
            value="" if body.get("value") is None else str(body["value"]),
            user_id=user.id,
        )
        return jsonify(record.to_dict()), 201

    @app.get(_v1_route("secrets/<key>/show"))
    @require_permission(
        uri="/secrets/{key}",
        on_deny="404",
        forbidden_message="Secret not found",
        group_fallback=False,
    )
    def show_secret_value(key: str):
        del key
        raise ApiError(
            "secret_value_retrieval_disabled",
            "Retrieving secret values through this endpoint is disabled in M8Flow.",
            404,
        )

    @app.get(_v1_route("secrets/<key>"))
    @require_permission(
        uri="/secrets/{key}",
        on_deny="404",
        forbidden_message="Secret not found",
        group_fallback=False,
    )
    def show_secret(key: str):
        if request.args.get("show_secret_value"):
            raise ApiError(
                "secret_value_retrieval_disabled",
                "Retrieving secret values through this endpoint is disabled in M8Flow.",
                404,
            )
        user = require_current_user()
        session = g.db_session
        # Reads tolerate All Tenants; the UI passes ?tenantId from the row it
        # opened, so a concrete tenant resolves whenever two tenants share a key.
        tenant_id = resolve_read_tenant_id(user)
        if tenant_id is None:
            raise ApiError(
                "tenant_required",
                "Select a tenant, or open this secret from the list, to view it.",
                400,
            )
        record = secrets.get_secret(session, tenant_id=tenant_id, key=key)
        return jsonify(record.to_dict())

    @app.put(_v1_route("secrets/<key>"))
    @require_permission(
        uri="/secrets/{key}",
        forbidden_message="Not allowed to manage secrets",
        group_fallback=False,
    )
    def put_secret(key: str):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        body = request.get_json(force=True) or {}
        if "value" not in body:
            raise ApiError("validation_error", "value is required", 400)
        secrets.update_secret(session, tenant_id=tenant_id, key=key, value=str(body["value"]))
        return jsonify({"ok": True})

    @app.delete(_v1_route("secrets/<key>"))
    @require_permission(
        uri="/secrets/{key}",
        forbidden_message="Not allowed to manage secrets",
        group_fallback=False,
    )
    def delete_secret(key: str):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        secrets.delete_secret(session, tenant_id=tenant_id, key=key)
        return jsonify({"ok": True})

    if is_unit_testing_environment():
        # Test-only: mints a token straight from client-supplied credentials, with no
        # Keycloak round-trip and no verification of the caller's claimed groups (see
        # routes/login_controller.py's module docstring for the real, browser-redirect
        # login flow). Registered only under unit_testing/testing so it can never be
        # reached — and never grants super-admin from an unauthenticated request — in
        # a real environment.
        @app.post(_v1_route("login"))
        def login():
            session = g.db_session
            body = request.get_json(force=True)
            tenant_id = body.get("tenant_id") or request.cookies.get(SELECTED_TENANT_COOKIE_NAME)
            if not tenant_id:
                raise ApiError("tenant_required", "tenant_id is required", 400)
            user = on_login_or_token_enrichment(
                session,
                username=body["username"],
                service=body.get("service") or "local",
                service_id=body.get("service_id") or body["username"],
                email=body.get("email"),
                active_tenant_id=tenant_id,
            )
            groups = body.get("groups") or []
            identity.sync_groups(session, user=user, group_identifiers=groups, tenant_id=tenant_id)
            token = encode_auth_token(user=user)
            response = jsonify({"access_token": token, "token_type": "Bearer"})
            set_selected_tenant_cookie(response, tenant_id)
            clear_dead_auth_realm_cookie(response)
            return response

    # Browser-redirect Keycloak login/logout (distinct from the JSON POST /v1.0/login
    # above): a full-page GET on the same path, dispatched separately by method.
    # See routes/login_controller.py.
    app.add_url_rule(
        _v1_route("login"),
        endpoint="browser_login",
        view_func=login_controller.login,
        methods=["GET"],
    )
    app.add_url_rule(
        _v1_route("login_return"),
        endpoint="login_return",
        view_func=login_controller.login_return,
        methods=["GET"],
    )
    app.add_url_rule(
        _v1_route("logout"),
        endpoint="logout",
        view_func=login_controller.logout,
        methods=["GET"],
    )
    app.add_url_rule(
        _v1_route("refresh"),
        endpoint="refresh_tokens",
        view_func=login_controller.refresh,
        methods=["POST"],
    )

    # Non-super-admin in-session tenant switch is served by the finalization
    # path (GET /v1.0/login?...&tenant=<slug>&tenant_finalization=1 ->
    # auth.try_finalize_shared_realm_session), which writes the active-org
    # attribute + refresh-remints the token. The former
    # /v1.0/switch-tenant prompt=none/iframe routes were retired: Keycloak 26
    # cannot silently re-mint an org-scoped token.

    # Deliberately still ungated (see start_process above for the same caveat):
    # m8flow.yml has no permission entry at all for /m8flow/external-forms*, so
    # gating this would newly deny every non-editor/tenant-admin role currently
    # able to submit an assigned task's external form -- needs a product
    # decision on the intended grant, not a guess here.
    @app.post(_v1_route("m8flow/external-forms/<int:work_item_id>/submit"))
    def submit_external_form(work_item_id: int):
        user = require_current_user()
        session = g.db_session
        tenant_id = require_tenant_id(user)
        payload = request.get_json(silent=True) or {}
        result = human_task.submit_external_form(
            session,
            tenant_id=tenant_id,
            work_item_id=work_item_id,
            user_id=user.id,
            task_payload=payload,
        )
        return jsonify({"process_instance_id": result.process_instance_id, "status": result.status})
