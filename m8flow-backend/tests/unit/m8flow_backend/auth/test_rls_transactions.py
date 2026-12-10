# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""RLS transaction callbacks must not load expired request ORM state."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, g
from sqlalchemy import event, select

from m8flow_core import api
from m8flow_backend.auth import bind
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups

DEMO = Path(__file__).resolve().parents[3] / "fixtures/collaboration-demo"


@pytest.fixture
def rls_request(db_session):
    tenant = ensure_tenant(db_session, tenant_id="orders", slug="orders")
    user = ensure_user(
        db_session, username="order-editor", service="https://example.test/realms/m8flow", service_id="order-editor",
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=["orders:editor"], tenant_id="orders")
    from m8flow_core.services.authorization import ensure_v1_role

    ensure_v1_role(db_session, tenant_id="orders", role_name="admin", user_ids=[user.id])
    db_session.commit()
    app = Flask(__name__)

    @app.before_request
    def authenticate():
        g.user = getattr(g, "user", user)
        g.db_session = db_session

    bind.install_tenant_runtime(app)
    return app, user


@pytest.fixture
def postgres_callback(monkeypatch, db_session):
    """Run the real RLS hook on SQLite, replacing only its driver connection."""
    calls = []
    connection = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        exec_driver_sql=lambda sql, params: calls.append((sql, params)),
    )
    apply_rls = bind.apply_postgres_rls
    inside_callback = False

    def apply(_connection):
        nonlocal inside_callback
        inside_callback = True
        try:
            apply_rls(connection)
        finally:
            inside_callback = False

    def forbid_orm_in_callback(_state):
        assert not inside_callback, "RLS callback attempted an ORM query"

    monkeypatch.setattr(bind, "apply_postgres_rls", apply)
    event.listen(db_session, "do_orm_execute", forbid_orm_in_callback)
    try:
        yield calls
    finally:
        event.remove(db_session, "do_orm_execute", forbid_orm_in_callback)


@pytest.mark.parametrize("boundary", ["commit", "rollback"])
@pytest.mark.parametrize("super_admin", [False, True])
def test_expired_actor_survives_root_and_nested_transactions(
    rls_request, db_session, postgres_callback, boundary, super_admin,
):
    app, user = rls_request
    if super_admin:
        sync_groups(db_session, user=user, group_identifiers=["super-admin"], tenant_id="orders")
        db_session.commit()
    with app.test_request_context("/v1.0/tasks", headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=orders"}):
        app.preprocess_request()
        getattr(db_session, boundary)()
        calls_before = len(postgres_callback)
        db_session.expire_all()
        assert db_session.scalar(select(1)) == 1
        with db_session.begin_nested():
            assert db_session.scalar(select(1)) == 1
        expected = [("app.current_tenant", "orders")]
        if super_admin:
            expected.insert(0, ("app.bypass_rls", "on"))
        assert [params for _, params in postgres_callback[calls_before:]] == expected * 2


def test_collaboration_start_with_expired_actor(rls_request, db_session, postgres_callback):
    app, user = rls_request
    user_id = user.id
    with api.authorization_policy_scope(api.DatabaseAuthorizationPolicy()):
        definition = api.execute_command(db_session, api.ImportBpmnProcessDefinitionCommand(
            tenant_id="orders", bpmn_identifier="orders/demo", user_id=user_id,
            source_bpmn_xml=(DEMO / "demo-bpmn-08-collaboration.bpmn").read_text(encoding="utf-8"),
        ))
        definition_id = definition.id
        db_session.commit()
        with app.test_request_context("/v1.0/tasks", headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=orders"}):
            app.preprocess_request()
            db_session.expire_all()
            instance = api.execute_command(db_session, api.InitializeProcessInstanceFromDefinitionCommand(
                tenant_id="orders", bpmn_process_definition_id=definition_id,
                process_initiator_id=user_id, bpmn_process_id="Order",
            ))
            assert instance.status == "user_input_required"
            assert instance.collaboration_correlation_key
            assert [(item.task_name, item.task_title) for item in instance.active_work_items] == [
                ("approve_order", "Approve order"),
            ]
            db_session.rollback()
        assert postgres_callback


def test_unresolved_request_cannot_load_actor_or_grant_bypass(monkeypatch):
    connection = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), exec_driver_sql=lambda *_: pytest.fail(
        "unresolved request must not receive RLS bypass",
    ))

    def forbidden():
        pytest.fail("RLS callback resolved request authorization")

    monkeypatch.setattr(bind, "is_super_admin_request", forbidden)
    monkeypatch.setattr(bind, "is_tenant_context_exempt_request", forbidden)
    with Flask(__name__).test_request_context("/v1.0/tasks"):
        bind.apply_postgres_rls(connection)


def test_rls_bypass_does_not_carry_between_requests(rls_request, db_session, postgres_callback):
    app, user = rls_request
    # Reused app contexts share flask.g, but each request must resolve its own bypass.
    with app.app_context():
        sync_groups(db_session, user=user, group_identifiers=["super-admin"], tenant_id="orders")
        db_session.commit()
        with app.test_request_context("/v1.0/tasks", headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=orders"}):
            app.preprocess_request()
            assert any(params == ("app.bypass_rls", "on") for _, params in postgres_callback)
        db_session.rollback()
        ordinary = ensure_user(
            db_session, username="ordinary", service="https://example.test/realms/m8flow", service_id="ordinary",
        )
        tenant = ensure_tenant(db_session, tenant_id="orders", slug="orders")
        ensure_membership(db_session, ordinary, tenant)
        sync_groups(db_session, user=ordinary, group_identifiers=["orders:editor"], tenant_id="orders")
        db_session.commit()
        postgres_callback.clear()
        with app.test_request_context("/v1.0/tasks", headers={"Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=orders"}):
            g.user = ordinary
            app.preprocess_request()
            assert postgres_callback
            assert all(params != ("app.bypass_rls", "on") for _, params in postgres_callback)



def test_exempt_request_does_not_resolve_auth_inside_callback(rls_request, db_session, postgres_callback):
    from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id

    app, _ = rls_request
    with app.test_request_context("/v1.0/status"):
        app.preprocess_request()
        db_session.rollback()
        token = set_context_tenant_id("orders")
        try:
            postgres_callback.clear()
            db_session.scalar(select(1))
            assert postgres_callback == []
        finally:
            reset_context_tenant_id(token)


@pytest.mark.parametrize("start_route", ["designer", "thin"])
def test_published_collaboration_demo_routes(db_engine, tmp_path, monkeypatch, start_route):
    from integration.collaboration_demo import assert_published_demo_starts

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))
    assert_published_demo_starts(start_route)
