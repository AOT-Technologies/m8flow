# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for closing the v1.py routes that authenticated but
never checked permission (architecture review follow-up to the
`@require_permission` decorator introduced in authorization/decorators.py).

Each of these routes now has an m8flow.yml-backed grant boundary: a role the
YAML explicitly lists should pass, and a role it omits should still be
denied. Assertions against `_uri_permitted` directly (the
`test_multi_org_db_grants.py` pattern) prove the real DB-grant boundary,
since editor/tenant-admin are covered unconditionally by
`_group_identifier_fallback` and can't tell a real grant from that escape
hatch. Route-level `client` calls on top of that prove `@require_permission`
is actually wired into the route, not just that the underlying grant exists.

`submit_external_form` (POST /v1.0/m8flow/external-forms/*) remains outside
this module because its grant boundary still needs a separate product decision.

claim_task/complete_task have no route-level HTTP deny test, unlike the
other routes below: `_provision_tenant_role` calls `ensure_v1_role(...,
role_name="user")` so the command layer (`ClaimTaskCommand`/
`CompleteTaskCommand`) doesn't also 403 for an unrelated reason, but that
puts every provisioned test user in a "t1:user" group --
`_group_identifier_fallback`'s loose `"/tasks" in path` substring match then
lets *any* such user claim/complete via the fallback regardless of their
real YAML role, an artifact of this test harness (real logins never sync a
"user" YAML role, only the six in VALID_TENANT_ROLE_NAMES). The
`_uri_permitted` assertions below aren't affected -- they check the DB-grant
layer directly, before the fallback ever runs -- so they remain the
authoritative proof for those two routes' deny boundary.
"""

from __future__ import annotations

from m8flow_backend import identity
from m8flow_backend.auth import encode_auth_token
from m8flow_backend.authorization import _resource_permitted
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

_TENANT_ID = "t1"
_SERVICE = "https://example.test/realms/m8flow"


def _resource_path_permitted(session, user, action: str, path: str) -> bool:
    return _resource_permitted(session, user, action, "tenant", path)


def _provision_tenant_role(db_session, *, username: str, group_name: str):
    """Mirrors a real login for a tenant role: membership, tenant-qualified
    group sync, m8flow.yml grants materialized into the DB, and a v1_role so
    command-layer authorization (a separate check `workflow.claim`/`complete`
    go through) doesn't also deny these requests for an unrelated reason.
    """
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id=_TENANT_ID, slug=_TENANT_ID)
    user = ensure_user(db_session, username=username, service=_SERVICE, service_id=username)
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=[f"{_TENANT_ID}:{group_name}"], tenant_id=_TENANT_ID)
    identity.import_yaml(db_session, tenant_id=_TENANT_ID)
    ensure_v1_role(db_session, tenant_id=_TENANT_ID, role_name="user", user_ids=(user.id,))
    db_session.commit()
    db_session.expire_all()
    db_session.refresh(user)
    return user


def _headers(user):
    return {"Authorization": f"Bearer {encode_auth_token(user=user)}"}


# -- Grant-boundary assertions (allow_uri / _uri_permitted directly) --------


def test_manage_tasks_grants_reviewer_and_submitter_claim_and_complete(db_session):
    for group_name in ("reviewer", "submitter"):
        user = _provision_tenant_role(db_session, username=f"{group_name}-manage", group_name=group_name)
        assert _resource_path_permitted(db_session, user, "update", "/tasks/1/claim") is True
        assert _resource_path_permitted(db_session, user, "create", "/tasks/1/complete") is True


def test_manage_tasks_denies_integrator_claim_and_complete(db_session):
    user = _provision_tenant_role(db_session, username="integrator-manage", group_name="integrator")
    assert _resource_path_permitted(db_session, user, "update", "/tasks/1/claim") is False
    assert _resource_path_permitted(db_session, user, "create", "/tasks/1/complete") is False


def test_read_tasks_grants_viewer_get_task_but_not_claim(db_session):
    user = _provision_tenant_role(db_session, username="viewer-get-task", group_name="viewer")
    assert _resource_path_permitted(db_session, user, "read", "/tasks/1") is True
    assert _resource_path_permitted(db_session, user, "update", "/tasks/1/claim") is False


def test_read_process_model_list_grants_viewer_but_not_reviewer(db_session):
    viewer = _provision_tenant_role(db_session, username="viewer-pm-list", group_name="viewer")
    reviewer = _provision_tenant_role(db_session, username="reviewer-pm-list", group_name="reviewer")
    assert _resource_path_permitted(db_session, viewer, "read", "/process-models") is True
    assert _resource_path_permitted(db_session, reviewer, "read", "/process-models") is False


def test_no_grant_matches_viewer_save_process_model(db_session):
    """PM:ALL only expands to /process-models/%, which never matches the bare
    /process-models create endpoint -- so even a role otherwise broad like
    viewer has no real grant to save a process model."""
    user = _provision_tenant_role(db_session, username="viewer-save-pm", group_name="viewer")
    assert _resource_path_permitted(db_session, user, "create", "/process-models") is False


def test_read_process_instance_list_grants_tenant_admin_but_not_viewer_or_reviewer(db_session):
    """tenant-wide instance read is tenant-admin only."""
    admin = _provision_tenant_role(db_session, username="admin-pi-list", group_name="tenant-admin")
    viewer = _provision_tenant_role(db_session, username="viewer-pi-list", group_name="viewer")
    reviewer = _provision_tenant_role(db_session, username="reviewer-pi-list", group_name="reviewer")
    assert _resource_path_permitted(db_session, admin, "read", "/process-instances") is True
    assert _resource_path_permitted(db_session, viewer, "read", "/process-instances") is False
    assert _resource_path_permitted(db_session, reviewer, "read", "/process-instances") is False


def test_submitter_can_start_and_list_own_process_instances_but_viewer_cannot_start(db_session):
    submitter = _provision_tenant_role(db_session, username="submitter-processes", group_name="submitter")
    viewer = _provision_tenant_role(db_session, username="viewer-processes", group_name="viewer")
    assert _resource_path_permitted(db_session, submitter, "create", "/process-instances") is True
    # own instances only -- no tenant-wide instance read, no model files.
    assert _resource_path_permitted(db_session, submitter, "read", "/process-instances/for-me") is True
    assert _resource_path_permitted(db_session, submitter, "read", "/process-instances") is False
    assert _resource_path_permitted(db_session, submitter, "read", "/process-instances/42") is False
    # The own-instance grant is a route target, not a prefix of instance routes.
    assert _resource_path_permitted(db_session, submitter, "read", "/process-instances/42/events") is False
    assert _resource_path_permitted(db_session, submitter, "read", "/process-instances/for-mex") is False
    assert _resource_path_permitted(db_session, submitter, "read", "/process-model-files/finance/a") is False
    # viewer reads own instances only, but keeps model files.
    assert _resource_path_permitted(db_session, viewer, "read", "/process-instances/for-me") is True
    assert _resource_path_permitted(db_session, viewer, "read", "/process-instances") is False
    assert _resource_path_permitted(db_session, viewer, "read", "/process-model-files/finance/a") is True
    assert _resource_path_permitted(db_session, viewer, "create", "/process-instances") is False


def test_permissions_check_reports_lifecycle_actions_as_the_routes_authorize_them(client, db_session):
    """lifecycle routes need ``execute`` on the instance.
    permissions-check must not read their POST as ``create``, which the
    submitter's start grant (create /process-instances*) would satisfy.
    Both unversioned and /v1.0-prefixed paths must behave identically."""
    lifecycle = {
        "/process-instances/{id}/suspend": ["POST"],
        "/process-instances/{id}/resume": ["POST"],
        "/process-instances/{id}/terminate": ["POST"],
        "/process-instances/{id}/retry": ["POST"],
        "/process-instances/42/terminate": ["POST"],
        "/process-instances": ["POST"],
        "/v1.0/process-instances/{id}/suspend": ["POST"],
        "/v1.0/process-instances/{id}/resume": ["POST"],
        "/v1.0/process-instances/{id}/terminate": ["POST"],
        "/v1.0/process-instances/{id}/retry": ["POST"],
        "/v1.0/process-instances/42/terminate": ["POST"],
        "/v1.0/process-instances": ["POST"],
    }
    expected = {
        "submitter": {
            "suspend": False,
            "resume": False,
            "terminate": False,
            "retry": False,
            "terminate42": False,
            "start": True,
            "v1_suspend": False,
            "v1_resume": False,
            "v1_terminate": False,
            "v1_retry": False,
            "v1_terminate42": False,
            "v1_start": True,
        },
        "editor": {
            "suspend": True,
            "resume": True,
            "terminate": True,
            "retry": True,
            "terminate42": True,
            "start": True,
            "v1_suspend": True,
            "v1_resume": True,
            "v1_terminate": True,
            "v1_retry": True,
            "v1_terminate42": True,
            "v1_start": True,
        },
    }
    for group_name, want in expected.items():
        user = _provision_tenant_role(db_session, username=f"{group_name}-lifecycle-check", group_name=group_name)
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
        results = client.post(
            "/v1.0/permissions-check", json={"requests_to_check": lifecycle}, headers=_headers(user)
        ).get_json()["results"]
        got = {
            action: results[f"/process-instances/{{id}}/{action}"]["POST"]
            for action in ("suspend", "resume", "terminate", "retry")
        }
        got["terminate42"] = results["/process-instances/42/terminate"]["POST"]
        got["start"] = results["/process-instances"]["POST"]
        got.update(
            {
                f"v1_{action}": results[f"/v1.0/process-instances/{{id}}/{action}"]["POST"]
                for action in ("suspend", "resume", "terminate", "retry")
            }
        )
        got["v1_terminate42"] = results["/v1.0/process-instances/42/terminate"]["POST"]
        got["v1_start"] = results["/v1.0/process-instances"]["POST"]
        assert got == want, group_name


def test_allow_uri_lifecycle_remap_for_versioned_and_unversioned(db_session):
    """allow_uri maps lifecycle POSTs to execute on the instance for both
    versioned (/v1.0/...) and unversioned paths, preventing submitters from
    gaining lifecycle execute access through their create start grant."""
    from m8flow_backend.authorization import allow_uri

    submitter = _provision_tenant_role(db_session, username="submitter-allow-uri-lifecycle", group_name="submitter")
    editor = _provision_tenant_role(db_session, username="editor-allow-uri-lifecycle", group_name="editor")

    for prefix in ("", "/v1.0"):
        for path in (
            f"{prefix}/process-instances/42/suspend",
            f"{prefix}/process-instances/42/resume",
            f"{prefix}/process-instances/42/terminate",
            f"{prefix}/process-instances/42/task-runs/5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca/retry",
            f"{prefix}/process-instances/{{id}}/terminate",
        ):
            assert allow_uri(submitter, "POST", path, session=db_session) is False, (prefix, path)
            assert allow_uri(editor, "POST", path, session=db_session) is True, (prefix, path)

        start_path = f"{prefix}/process-instances"
        assert allow_uri(submitter, "POST", start_path, session=db_session) is True, start_path
        assert allow_uri(editor, "POST", start_path, session=db_session) is True, start_path


def test_read_secrets_grants_integrator_but_not_editor_or_reviewer(db_session):
    integrator = _provision_tenant_role(db_session, username="integrator-secrets", group_name="integrator")
    reviewer = _provision_tenant_role(db_session, username="reviewer-secrets", group_name="reviewer")
    assert _resource_path_permitted(db_session, integrator, "read", "/secrets") is True
    assert _resource_path_permitted(db_session, reviewer, "read", "/secrets") is False


def test_manage_secret_items_grants_integrator_but_not_viewer(db_session):
    integrator = _provision_tenant_role(db_session, username="integrator-put-secret", group_name="integrator")
    viewer = _provision_tenant_role(db_session, username="viewer-put-secret", group_name="viewer")
    assert _resource_path_permitted(db_session, integrator, "update", "/secrets/api-key") is True
    assert _resource_path_permitted(db_session, viewer, "update", "/secrets/api-key") is False


# -- Route-level wiring: prove @require_permission is actually applied ------


def test_claim_task_route_lets_reviewer_reach_the_command(client, db_session):
    """A granted role must not be blocked at the permission gate -- the 999999
    id doesn't exist, so this should fail downstream (not-found from the
    command layer), never with permission_denied."""
    user = _provision_tenant_role(db_session, username="reviewer-claim-route", group_name="reviewer")
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
    response = client.put("/v1.0/tasks/999999/claim", headers=_headers(user))
    assert response.status_code != 403
    assert response.get_json()["error_code"] != "permission_denied"


def test_list_process_models_route_hides_denial_as_empty_list(client, db_session):
    user = _provision_tenant_role(db_session, username="reviewer-list-pm-route", group_name="reviewer")
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
    response = client.get("/v1.0/process-models", headers=_headers(user))
    assert response.status_code == 200
    assert response.get_json() == []


def test_list_secrets_route_hides_denial_as_empty_list(client, db_session):
    user = _provision_tenant_role(db_session, username="reviewer-list-secrets-route", group_name="reviewer")
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
    response = client.get("/v1.0/secrets", headers=_headers(user))
    assert response.status_code == 200
    assert response.get_json() == {
        "results": [],
        "pagination": {"count": 0, "total": 0, "pages": 0},
    }


def test_put_secret_route_denies_viewer_with_403(client, db_session):
    user = _provision_tenant_role(db_session, username="viewer-put-secret-route", group_name="viewer")
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
    response = client.put(
        "/v1.0/secrets/api-key", headers=_headers(user), json={"value": "shh"}
    )
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"


def test_editor_reaches_authorized_routes_and_process_definition_import(client, db_session):
    """Editor access follows the explicit resource-pair grants.

    The catalog POST uses the core ``process_definition.import`` resource;
    its invalid sample BPMN must fail validation downstream, not at the
    authorization boundary.
    """
    user = _provision_tenant_role(db_session, username="editor-smoke", group_name="editor")
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, _TENANT_ID)
    headers = _headers(user)

    assert client.get("/v1.0/process-models", headers=headers).status_code == 200
    assert client.get("/v1.0/process-instances", headers=headers).status_code == 200
    assert client.get("/v1.0/secrets", headers=headers).status_code == 200
    assert client.put("/v1.0/tasks/999999/claim", headers=headers).status_code != 403
    assert client.post("/v1.0/tasks/999999/complete", headers=headers, json={}).status_code != 403
    assert client.get("/v1.0/tasks/999999", headers=headers).status_code != 403
    assert client.post(
        "/v1.0/process-models", headers=headers, json={"path": "g:m", "xml": "<bpmn/>"}
    ).status_code != 403
    assert client.put("/v1.0/secrets/api-key", headers=headers, json={"value": "shh"}).status_code == 403
