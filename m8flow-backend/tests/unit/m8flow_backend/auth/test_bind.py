# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from flask import g, request

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.errors import ApiError
from m8flow_backend.auth.tenant_context import (
    SELECTED_TENANT_COOKIE_NAME,
    TENANT_SELECTION_HEADER_NAME,
    get_context_tenant_id,
    reset_context_tenant_id,
    set_context_tenant_id,
)
from m8flow_backend.auth.bind import apply_postgres_rls, bind_request_tenant, require_tenant_id, resolve_request_tenant
from m8flow_backend.integrations.auth.base.models import Membership, TenantRef, VerifiedClaims


class _FakeDialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeCursor:
    def __init__(self, owner: "_FakeConnection") -> None:
        self.owner = owner

    def execute(self, sql: str, params: tuple | None = None) -> None:
        self.owner.calls.append((sql, params))

    def close(self) -> None:
        self.owner.close_calls += 1


class _FakeConnection:
    def __init__(self, dialect_name: str) -> None:
        self.dialect = _FakeDialect(dialect_name)
        self.calls: list[tuple[str, tuple | None]] = []
        self.connection = self
        self.close_calls = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def exec_driver_sql(self, sql: str, params: tuple | None = None) -> None:
        # PostgreSQL SET / SET LOCAL cannot take bind parameters. psycopg3
        # emits $1 and the server raises SyntaxError, aborting the request
        # transaction so every subsequent query 500s.
        if sql.strip().upper().startswith("SET ") and params:
            raise RuntimeError("postgres SET does not accept bind parameters")
        self.calls.append((sql, params))


def _login(client, db_session, *, username: str, groups: list[str], tenant_id: str):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=groups, tenant_id=tenant_id)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name="user", user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def test_cookie_binds_tenant_on_protected_route(client, db_session):
    _user, token = _login(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.get("/v1.0/onboarding", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.get_json()["tenant_id"] == "t1"
    # Home reads instructions.length on every non-empty onboarding response.
    assert response.get_json()["instructions"] == ""
    tasks = client.get("/v1.0/tasks", headers={"Authorization": f"Bearer {token}"})
    assert tasks.status_code == 200


def _sync_and_reconcile(session, user):
    """Group sync, tenant binding, task reconcile: the order a request runs them in."""
    from m8flow_backend.auth import sync_groups_from_token
    from m8flow_backend.auth.bind import _reconcile_lane_tasks

    sync_groups_from_token(session, user=user, decoded={}, tenant_id="t1")
    g.db_session, g.user = session, user
    bind_request_tenant("t1")
    _reconcile_lane_tasks()


def test_group_sync_reconciles_pending_tasks_on_every_sync(app, db_session, monkeypatch):
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel
    from m8flow_core.models.group import GroupModel
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(
        db_session,
        username="submitter",
        service="https://example.test/realms/m8flow",
        service_id="submitter-1",
    )
    ensure_membership(db_session, user, tenant)
    db_session.flush()
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(
        "m8flow_backend.identity.tenant_permission_seed_current",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "m8flow_backend.workflow.reconcile_pending_tasks_for_user",
        lambda _session, *, tenant_id, user_id: calls.append((tenant_id, user_id)) or [],
    )
    claims = VerifiedClaims(
        subject="submitter-1",
        issuer="https://example.test/realms/m8flow",
        username="submitter",
        memberships=[
            Membership(
                tenant_ref=TenantRef(id="t1"),
                roles=["submitter"],
                groups=["Submitters"],
                roles_complete=True,
            )
        ],
    )
    with app.test_request_context("/v1.0/onboarding"):
        g.verified_claims = claims
        _sync_and_reconcile(db_session, user)
        _sync_and_reconcile(db_session, user)

    # Reconcile runs even when membership is unchanged, so a lane task that
    # core could not assign at creation still heals on the next request.
    assert calls == [(tenant.id, user.id), (tenant.id, user.id)]
    lane_group_id = resolve_lane_assignment_id("Submitters", tenant.id)
    lane_group = db_session.get(GroupModel, lane_group_id)
    assert lane_group is not None
    assert lane_group.name == "t1:Submitters"
    assert lane_group.identifier == "t1:Submitters"
    assert (
        db_session.query(UserGroupAssignmentModel)
        .filter_by(user_id=user.id, group_id=lane_group_id)
        .count()
        == 1
    )


def test_group_sync_rejects_lifecycle_user_when_execute_grants_are_missing(
    app, db_session, monkeypatch
):
    from m8flow_backend.auth import sync_groups_from_token

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(
        db_session,
        username="editor",
        service="https://example.test/realms/m8flow",
        service_id="editor-1",
    )
    ensure_membership(db_session, user, tenant)
    db_session.flush()
    monkeypatch.setattr(
        "m8flow_backend.identity.tenant_permission_seed_current",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "m8flow_backend.identity.missing_lifecycle_execute_grants",
        lambda *_args, **_kwargs: ("t1:editor:process.resume",),
    )
    claims = VerifiedClaims(
        subject="editor-1",
        issuer="https://example.test/realms/m8flow",
        username="editor",
        memberships=[
            Membership(
                tenant_ref=TenantRef(id="t1"),
                roles=["editor"],
                groups=[],
            )
        ],
    )

    with app.test_request_context("/v1.0/onboarding"):
        g.verified_claims = claims
        with pytest.raises(ApiError) as exc_info:
            sync_groups_from_token(db_session, user=user, decoded={}, tenant_id="t1")

    assert exc_info.value.error_code == "lifecycle_permissions_unavailable"
    assert exc_info.value.status_code == 503
    assert "t1:editor:process.resume" in exc_info.value.message


def test_group_sync_keeps_authentication_alive_when_reconciliation_fails(
    app, db_session, monkeypatch, caplog
):

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(
        db_session,
        username="submitter",
        service="https://example.test/realms/m8flow",
        service_id="submitter-1",
    )
    ensure_membership(db_session, user, tenant)
    db_session.flush()
    monkeypatch.setattr(
        "m8flow_backend.identity.tenant_permission_seed_current",
        lambda *_args, **_kwargs: True,
    )

    def fail_reconciliation(*_args, **_kwargs):
        raise RuntimeError("temporary reconciliation failure")

    monkeypatch.setattr(
        "m8flow_backend.workflow.reconcile_pending_tasks_for_user",
        fail_reconciliation,
    )
    claims = VerifiedClaims(
        subject="submitter-1",
        issuer="https://example.test/realms/m8flow",
        username="submitter",
        memberships=[
            Membership(
                tenant_ref=TenantRef(id="t1"),
                roles=["submitter"],
                groups=["Submitters"],
                roles_complete=True,
            )
        ],
    )

    with app.test_request_context("/v1.0/onboarding"):
        g.verified_claims = claims
        _sync_and_reconcile(db_session, user)

    assert user.id is not None
    assert "Pending-task reconciliation failed" in caplog.text


def test_group_sync_assigns_existing_lane_task_without_claiming_it(app, db_session, monkeypatch):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.work_item_user import WorkItemUserModel
    from m8flow_core.models.process_instance import ProcessInstanceModel, ProcessInstanceStatus
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(
        db_session,
        username="submitter",
        service="https://example.test/realms/m8flow",
        service_id="submitter-1",
    )
    ensure_membership(db_session, user, tenant)
    lane_group_id = resolve_lane_assignment_id("Submitters", tenant.id)
    db_session.add(
            GroupModel(
                id=lane_group_id,
                name=f"{tenant.id}:submitters",
                identifier=f"{tenant.id}:submitters",
                authorization_key=f"authorization:{tenant.id}:submitters",
        )
    )
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant.id,
        process_model_identifier="approval/process",
        process_model_display_name="Approval process",
        process_initiator_id=user.id,
        status=ProcessInstanceStatus.user_input_required.value,
    )
    db_session.add(instance)
    db_session.flush()
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant.id,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="approval/process",
        properties_json={},
    )
    db_session.add(definition)
    db_session.flush()
    process = BpmnProcessModel(
        m8f_tenant_id=tenant.id,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash=uuid.uuid4().hex,
    )
    db_session.add(process)
    db_session.flush()
    task_definition = TaskDefinitionModel(
        m8f_tenant_id=tenant.id,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier="submit",
        bpmn_name="Submit",
        typename="UserTask",
        properties_json={},
    )
    db_session.add(task_definition)
    db_session.flush()
    runtime_task = TaskModel(
        m8f_tenant_id=tenant.id,
        guid="submit-task",
        bpmn_process_id=process.id,
        process_instance_id=instance.id,
        task_definition_id=task_definition.id,
        state="READY",
        properties_json={"lane": "Submitters"},
        json_data_hash=uuid.uuid4().hex,
        python_env_data_hash=uuid.uuid4().hex,
    )
    db_session.add(runtime_task)
    db_session.flush()
    task = WorkItemModel(
        m8f_tenant_id=tenant.id,
        process_instance_id=instance.id,
        task_guid=runtime_task.guid,
        lane_assignment_id=lane_group_id,
        task_status="READY",
        completed=False,
        actual_owner_id=None,
    )
    db_session.add(task)
    db_session.flush()
    monkeypatch.setattr(
        "m8flow_backend.identity.tenant_permission_seed_current",
        lambda *_args, **_kwargs: True,
    )
    claims = VerifiedClaims(
        subject="submitter-1",
        issuer="https://example.test/realms/m8flow",
        username="submitter",
        memberships=[
            Membership(
                tenant_ref=TenantRef(id="t1"),
                roles=["submitter"],
                groups=["Submitters"],
                roles_complete=True,
            )
        ],
    )

    with app.test_request_context("/v1.0/onboarding"):
        g.verified_claims = claims
        _sync_and_reconcile(db_session, user)

    assignments = db_session.query(WorkItemUserModel).filter_by(work_item_id=task.id).all()
    lane_group = db_session.get(GroupModel, lane_group_id)
    assert lane_group is not None
    assert lane_group.identifier == f"{tenant.id}:Submitters"
    assert [(assignment.user_id, assignment.added_by) for assignment in assignments] == [
        (user.id, "lane_assignment")
    ]
    assert task.actual_owner_id is None


def test_fail_closed_without_tenant_on_protected_route(client, db_session):
    _user, token = _login(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    response = client.get("/v1.0/onboarding", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_required"


def test_exempt_path_does_not_require_tenant(client):
    response = client.get("/v1.0/status")
    assert response.status_code == 200


def test_header_allowed_when_user_belongs(client, db_session):
    _user, token = _login(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    response = client.get(
        "/v1.0/onboarding",
        headers={
            "Authorization": f"Bearer {token}",
            TENANT_SELECTION_HEADER_NAME: "t1",
        },
    )
    assert response.status_code == 200
    assert response.get_json()["tenant_id"] == "t1"


def test_header_rejected_when_user_does_not_belong(client, db_session):
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    _user, token = _login(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    response = client.get(
        "/v1.0/onboarding",
        headers={
            "Authorization": f"Bearer {token}",
            TENANT_SELECTION_HEADER_NAME: "t2",
        },
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_override_forbidden"


def test_cookie_wins_over_jwt_claim_for_multi_org_membership(app, db_session):
    ensure_tenant(db_session, tenant_id="org-a", slug="org-a")
    ensure_tenant(db_session, tenant_id="org-b", slug="org-b")
    db_session.commit()
    user = SimpleNamespace(
        groups=[SimpleNamespace(identifier="org-b:reviewer")], service_id=None, username=None
    )
    # VerifiedClaims is the contract resolve_request_tenant reads  -- active_tenant_ref carries
    # the explicit m8flow_tenant_id claim (org-a) and memberships carries
    # every organization (org-a, org-b), mirroring the raw payload this test
    # used to poke g.decoded_token with directly.
    claims = VerifiedClaims(
        subject="user-1",
        issuer="https://example.test/realms/m8flow",
        active_tenant_ref=TenantRef(id="org-a"),
        memberships=[
            Membership(tenant_ref=TenantRef(id="org-a", alias="org-a")),
            Membership(tenant_ref=TenantRef(id="org-b", alias="org-b")),
        ],
    )
    with app.test_request_context(
        "/v1.0/onboarding",
        headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=org-b"},
    ):
        g.user = user
        g.verified_claims = claims
        g.db_session = db_session
        resolve_request_tenant()
        assert g.m8flow_tenant_id == "org-b"


def test_super_admin_without_cookie_stays_exempt(client, db_session):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/master",
        service_id="root",
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=["super-admin"], tenant_id="t1")
    ensure_v1_role(db_session, tenant_id="t1", role_name="user", user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    response = client.get("/v1.0/onboarding", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


def test_super_admin_tenant_id_query_binds_override(client, db_session):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    user = ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/master",
        service_id="root",
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=["super-admin"], tenant_id="t1")
    ensure_v1_role(db_session, tenant_id="t1", role_name="user", user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    response = client.get(
        "/v1.0/onboarding",
        query_string={"tenantId": "t2"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json()["tenant_id"] == "t2"


def test_postgres_sets_current_tenant_from_request(app):
    connection = _FakeConnection("postgresql")
    with app.test_request_context("/v1.0/tasks"):
        g.m8flow_tenant_id = "tenant-a"
        apply_postgres_rls(connection)
    assert connection.calls == [
        ("SELECT set_config(%s, %s, true)", ("app.current_tenant", "tenant-a")),
    ]


def test_postgres_sets_current_tenant_from_contextvar():
    connection = _FakeConnection("postgresql")
    token = set_context_tenant_id("tenant-b")
    try:
        apply_postgres_rls(connection)
    finally:
        reset_context_tenant_id(token)
    assert connection.calls == [
        ("SELECT set_config(%s, %s, true)", ("app.current_tenant", "tenant-b")),
    ]


def test_postgres_missing_tenant_does_nothing():
    connection = _FakeConnection("postgresql")
    apply_postgres_rls(connection)
    assert connection.calls == []
    assert connection.close_calls == 0


def test_non_postgres_does_nothing():
    connection = _FakeConnection("sqlite")
    apply_postgres_rls(connection)
    assert connection.calls == []


def test_postgres_super_admin_without_tenant_sets_bypass_only(app):
    connection = _FakeConnection("postgresql")
    with app.test_request_context("/v1.0/onboarding"):
        request.environ["m8flow.rls_super_admin"] = True
        request.environ["m8flow.rls_tenant_exempt"] = True
        apply_postgres_rls(connection)
    assert connection.calls == [
        ("SELECT set_config(%s, %s, true)", ("app.bypass_rls", "on")),
    ]


def test_postgres_super_admin_with_tenant_sets_bypass_and_current(app):
    connection = _FakeConnection("postgresql")
    with app.test_request_context("/v1.0/onboarding"):
        request.environ["m8flow.rls_super_admin"] = True
        g.m8flow_tenant_id = "t2"
        apply_postgres_rls(connection)
    assert connection.calls == [
        ("SELECT set_config(%s, %s, true)", ("app.bypass_rls", "on")),
        ("SELECT set_config(%s, %s, true)", ("app.current_tenant", "t2")),
    ]


def test_postgres_exempt_non_super_admin_skips_session_flags(app):
    connection = _FakeConnection("postgresql")
    with app.test_request_context("/v1.0/status"):
        request.environ["m8flow.rls_tenant_exempt"] = True
        g.m8flow_tenant_id = "tenant-a"
        apply_postgres_rls(connection)
    assert connection.calls == []


def test_resolve_request_tenant_direct_cookie_bind(app, db_session):
    ensure_tenant(db_session, tenant_id="t1", slug="t1")
    db_session.commit()
    user = SimpleNamespace(groups=[SimpleNamespace(identifier="t1:editor")])
    with app.test_request_context(
        "/v1.0/tasks",
        headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=t1"},
    ):
        g.user = user
        g.db_session = db_session
        resolve_request_tenant()
        assert g.m8flow_tenant_id == "t1"
        assert get_context_tenant_id() == "t1"


def test_cookie_fallback_rejected_when_user_does_not_belong(client, db_session):
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    _user, token = _login(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    response = client.get("/v1.0/onboarding", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_override_forbidden"


def test_cookie_fallback_rejected_in_direct_resolve(app, db_session):
    ensure_tenant(db_session, tenant_id="t1", slug="t1")
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    user = SimpleNamespace(groups=[SimpleNamespace(identifier="t1:editor")])
    with app.test_request_context(
        "/v1.0/tasks",
        headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=t2"},
    ):
        g.user = user
        g.db_session = db_session
        try:
            resolve_request_tenant()
            raised = None
        except Exception as exc:  # noqa: BLE001 -- assert ApiError below
            raised = exc
    from m8flow_backend.errors import ApiError

    assert isinstance(raised, ApiError)
    assert raised.error_code == "tenant_override_forbidden"


ORG_UUID = "5da23392-2e02-4aa3-96b2-0d16a29dfe78"


def _org_claims(org_id: str, alias: str) -> VerifiedClaims:
    ref = TenantRef(id=org_id, alias=alias)
    return VerifiedClaims(
        subject="user-1",
        issuer="https://example.test/realms/m8flow",
        active_tenant_ref=ref,
        memberships=[Membership(tenant_ref=ref)],
    )


def _non_admin():
    return SimpleNamespace(groups=[], service_id=None, username=None)


def test_an_org_uuid_binds_the_tenant_row_through_the_callers_token(app, db_session):
    """A Keycloak organization UUID has no tenant row; the caller's own token maps it
    through the organization alias, so every route and the RLS setting get the row id."""
    ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    db_session.commit()
    connection = _FakeConnection("postgresql")
    with app.test_request_context("/v1.0/tasks"):
        g.db_session = db_session
        g.verified_claims = _org_claims(ORG_UUID, "acme")
        assert bind_request_tenant(ORG_UUID) == "t-acme"
        apply_postgres_rls(connection)
    assert ("SELECT set_config(%s, %s, true)", ("app.current_tenant", "t-acme")) in connection.calls


def test_an_org_uuid_outside_the_callers_token_is_not_mapped(app, db_session):
    ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    db_session.commit()
    with app.test_request_context("/v1.0/tasks"):
        g.db_session = db_session
        g.verified_claims = _org_claims("other-org", "other")
        assert bind_request_tenant(ORG_UUID) == ORG_UUID


@pytest.mark.parametrize("cookie", [ORG_UUID, "acme"])
def test_require_tenant_id_returns_the_tenant_row_id(app, db_session, cookie):
    ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    db_session.commit()
    with app.test_request_context(
        "/v1.0/m8flow/nats-tokens", headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}={cookie}"}
    ):
        g.db_session = db_session
        g.verified_claims = _org_claims(ORG_UUID, "acme")
        assert require_tenant_id(_non_admin()) == "t-acme"
        assert g.m8flow_tenant_id == "t-acme"


@pytest.mark.parametrize("header", [None, "org-b"])
@pytest.mark.parametrize("token_tenant", [None, "org-b"])
def test_a_cookie_for_another_tenant_is_refused_not_replaced(app, db_session, token_tenant, header):
    """Binding org-b here would move the user silently, while routes that read the
    cookie again would serve org-a."""
    for tenant_id in ("org-a", "org-b"):
        ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    db_session.commit()
    headers = {"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=org-a"}
    if header:
        headers[TENANT_SELECTION_HEADER_NAME] = header
    claims = VerifiedClaims(
        subject="user-1",
        issuer="https://example.test/realms/m8flow",
        active_tenant_ref=TenantRef(id=token_tenant) if token_tenant else None,
        memberships=[Membership(tenant_ref=TenantRef(id="org-b", alias="org-b"))],
    )

    def resolve(path):
        with app.test_request_context(path, headers=headers):
            g.user = SimpleNamespace(
                groups=[SimpleNamespace(identifier="org-b:editor")], service_id=None, username=None
            )
            g.verified_claims = claims
            g.db_session = db_session
            resolve_request_tenant()
            return getattr(g, "m8flow_tenant_id", None)

    with pytest.raises(ApiError, match="do not have access to the selected tenant") as error:
        resolve("/v1.0/process-models")
    assert error.value.error_code == "tenant_override_forbidden"
    # The tenant switcher and a new sign-in must keep working, or the user could not leave org-a.
    for path in ("/m8flow/organization-memberships", "/login", "/logout"):
        assert resolve(f"/v1.0{path}") in (None, "org-b"), path
    if token_tenant:
        assert resolve("/v1.0/login_return") == "org-b"
