# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.authorization import allow_uri
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.integrations.auth.base.models import Group, Membership, TenantRef, User, VerifiedClaims
from m8flow_backend.integrations.auth.base.roles import SUPER_ADMIN_ROLE
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME


def _login_user(client, db_session, *, username: str, groups: list[str], tenant_id: str):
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


def test_editor_onboarding_and_tasks(client, db_session):
    _user, token = _login_user(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    onboarding = client.get("/v1.0/onboarding", headers=headers)
    assert onboarding.status_code == 200
    tasks = client.get("/v1.0/tasks", headers=headers)
    assert tasks.status_code == 200


def test_reviewer_onboarding_and_tasks_multi_org(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["org-a:reviewer"], tenant_id="org-a"
    )
    headers = {"Authorization": f"Bearer {token}"}
    first = client.get("/v1.0/onboarding", headers=headers)
    assert first.status_code == 200

    from m8flow_core.services.authorization import ensure_v1_role

    tenant_b = ensure_tenant(db_session, tenant_id="org-b", slug="org-b")
    ensure_membership(db_session, user, tenant_b)
    sync_groups(db_session, user=user, group_identifiers=["org-b:reviewer"], tenant_id="org-b")
    ensure_v1_role(db_session, tenant_id="org-b", role_name="user", user_ids=(user.id,))
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "org-b")
    second = client.get("/v1.0/onboarding", headers=headers)
    assert second.status_code == 200
    assert second.get_json()["tenant_id"] == "org-b"
    tasks = client.get("/v1.0/tasks", headers=headers)
    assert tasks.status_code == 200


def test_status_is_public(client):
    response = client.get("/v1.0/status")
    assert response.status_code == 200


def test_allow_uri_short_circuits_on_verified_super_admin_role(app, db_session):
    user = ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/master",
        service_id="root",
    )
    db_session.commit()
    with app.test_request_context("/v1.0/onboarding"):
        from flask import g

        g.verified_claims = VerifiedClaims(
            subject="root",
            issuer="https://example.test/realms/master",
            username="root",
            roles=[SUPER_ADMIN_ROLE],
        )
        assert allow_uri(user, "GET", "/v1.0/onboarding", session=db_session) is True


def test_allow_uri_does_not_elevate_a_different_actor_from_request_claims(app, db_session):
    ensure_user(
        db_session,
        username="root",
        service="https://example.test/realms/master",
        service_id="root",
    )
    editor = ensure_user(
        db_session,
        username="editor",
        service="https://example.test/realms/m8flow",
        service_id="editor-1",
    )
    db_session.commit()
    with app.test_request_context("/v1.0/onboarding"):
        from flask import g

        g.verified_claims = VerifiedClaims(
            subject="root",
            issuer="https://example.test/realms/master",
            username="root",
            roles=[SUPER_ADMIN_ROLE],
        )
        assert allow_uri(editor, "GET", "/v1.0/onboarding", session=db_session) is False


class _ThinTokenProvider:
    issuer = "https://example.test/realms/m8flow"

    def verify_token(self, token: str) -> VerifiedClaims:
        del token
        return VerifiedClaims(
            subject="kc-editor-1",
            issuer=self.issuer,
            username="editor",
            roles=[],
            memberships=[
                Membership(tenant_ref=TenantRef(id="t1", alias="t1"), roles=[], groups=[]),
                Membership(tenant_ref=TenantRef(id="t2", alias="t2"), roles=[], groups=[]),
            ],
            jwt_claims={
                "sub": "kc-editor-1",
                "iss": self.issuer,
                "preferred_username": "editor",
            },
        )

    def list_memberships(self, *, username: str) -> list[Membership]:
        del username
        return [
            Membership(
                tenant_ref=TenantRef(id="t1", alias="t1"),
                roles=["editor"],
                groups=["editor"],
            ),
            Membership(
                tenant_ref=TenantRef(id="t2", alias="t2"),
                roles=["reviewer"],
                groups=["reviewer"],
            ),
        ]


    @property
    def directory_admin(self):
        return self

    def get_member(self, *, username, tenant_ref):
        return User("kc-editor-1", username)

    def list_member_groups(self, *, username, tenant_ref):
        membership = next(m for m in self.list_memberships(username=username) if m.tenant_ref.id == tenant_ref.id)
        return [Group(identifier, tenant_ref=tenant_ref) for identifier in membership.groups]

    def roles_for_group(self, group):
        membership = next(m for m in self.list_memberships(username="editor") if m.tenant_ref.id == group.tenant_ref.id)
        return membership.roles


def test_stale_shared_realm_user_thin_token_enriches_active_org_groups(
    client, db_session, monkeypatch
):
    from m8flow_core.services.authorization import ensure_v1_role

    issuer = _ThinTokenProvider.issuer
    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    user = ensure_user(
        db_session,
        username="editor",
        service=issuer,
        service_id="kc-editor-1",
    )
    ensure_membership(db_session, user, tenant)
    ensure_v1_role(db_session, tenant_id="t1", role_name="user", user_ids=(user.id,))
    db_session.commit()

    provider = _ThinTokenProvider()
    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", lambda: provider)

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(
        {
            "sub": "kc-editor-1",
            "iss": issuer,
            "preferred_username": "editor",
            "exp": int(time.time()) + 3600,
        },
        private_key,
        algorithm="RS256",
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    headers = {"Authorization": f"Bearer {token}"}

    onboarding = client.get("/v1.0/onboarding", headers=headers)
    assert onboarding.status_code == 200
    tasks = client.get("/v1.0/tasks", headers=headers)
    assert tasks.status_code == 200

    db_session.expire_all()
    db_session.refresh(user)
    identifiers = {getattr(group, "identifier", "") for group in user.groups}
    assert "t1:editor" in identifiers
    assert "t2:reviewer" not in identifiers


def test_a_login_through_another_keycloak_host_keeps_the_users_row(client, db_session, monkeypatch):
    """Member sync can leave a user's row under the internal Keycloak URL. A login through
    the public URL is the same Keycloak user, so it must keep that row rather than mint a
    second one that later makes the username ambiguous."""
    from sqlalchemy import select

    from m8flow_core.models.user import UserModel
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    user = ensure_user(
        db_session,
        username="editor",
        service="http://keycloak-internal:8080/realms/m8flow",
        service_id="kc-editor-1",
    )
    ensure_membership(db_session, user, tenant)
    ensure_v1_role(db_session, tenant_id="t1", role_name="user", user_ids=(user.id,))
    db_session.commit()

    provider = _ThinTokenProvider()
    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", lambda: provider)
    token = jwt.encode(
        {
            "sub": "kc-editor-1",
            "iss": provider.issuer,
            "preferred_username": "editor",
            "exp": int(time.time()) + 3600,
        },
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        algorithm="RS256",
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200

    db_session.expire_all()
    rows = db_session.scalars(select(UserModel).where(UserModel.service_id == "kc-editor-1")).all()
    assert [row.id for row in rows] == [user.id]


SUBMITTERS_LANE_BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "submitters_lane.bpmn"


class _SubmitterThinTokenProvider(_ThinTokenProvider):
    """Thin token (no groups); the directory puts editor in Submitters in both orgs."""

    removed_from_submitters = False
    directory_unavailable = False

    def list_member_groups(self, *, username, tenant_ref):
        if self.directory_unavailable:
            from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable
            raise ProviderUnavailable("directory unavailable")
        return super().list_member_groups(username=username, tenant_ref=tenant_ref)

    def verify_token(self, token: str) -> VerifiedClaims:
        claims = super().verify_token(token)
        if not self.removed_from_submitters:
            return claims
        # A cryptographically verified but stale full claim still lists Submitters.
        from dataclasses import replace

        return replace(claims, memberships=[
            Membership(tenant_ref=TenantRef(id="t1", alias="t1"), roles=["editor"], groups=["Submitters"]),
            Membership(tenant_ref=TenantRef(id="t2", alias="t2"), roles=["editor"], groups=["Submitters"]),
        ])

    def list_memberships(self, *, username: str) -> list[Membership]:
        del username
        return [
            Membership(tenant_ref=TenantRef(id="t1", alias="t1"), roles=["editor"],
                       groups=["Designers"] if self.removed_from_submitters else ["Submitters"]),
            Membership(tenant_ref=TenantRef(id="t2", alias="t2"), roles=["editor"], groups=["Submitters"]),
        ]


def test_lane_member_sees_task_started_while_their_other_org_was_active(
    client, db_session, monkeypatch, tmp_path
):
    """core skips a lane member whose active org (tenant_specific_field_1)
    was another tenant when the task materialized. Their lane membership does not
    change when they return, so the next request must still reconcile the task
    (also when the lane was partially assigned to another member at creation)."""
    from m8flow_core.services.authorization import ensure_v1_role

    from m8flow_backend import catalog, identity, workflow

    issuer = _SubmitterThinTokenProvider.issuer
    t1 = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    t2 = ensure_tenant(db_session, tenant_id="t2", slug="t2")

    admin = ensure_user(db_session, username="admin", service=issuer, service_id="kc-admin-1")
    ensure_membership(db_session, admin, t1)
    sync_groups(db_session, user=admin, group_identifiers=["t1:admin"], tenant_id="t1")
    ensure_v1_role(db_session, tenant_id="t1", role_name="admin", user_ids=(admin.id,))

    editor = ensure_user(db_session, username="editor", service=issuer, service_id="kc-editor-1")
    ensure_membership(db_session, editor, t1)
    sync_groups(db_session, user=editor, group_identifiers=["t1:editor"], tenant_id="t1")
    identity.sync_lane_groups(db_session, user=editor, tenant_id="t1", lane_group_identifiers=["Submitters"])
    ensure_v1_role(db_session, tenant_id="t1", role_name="user", user_ids=(editor.id,))
    # editor's latest request was in org t2, so core's tenant filter skips them
    # when the t1 instance materializes its Submitters task.
    ensure_membership(db_session, editor, t2)
    submitter = ensure_user(db_session, username="submitter", service=issuer, service_id="kc-submitter-1")
    ensure_membership(db_session, submitter, t1)
    identity.sync_lane_groups(db_session, user=submitter, tenant_id="t1", lane_group_identifiers=["Submitters"])
    db_session.commit()

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    catalog.save(
        db_session,
        path="requests/submit",
        xml=SUBMITTERS_LANE_BPMN.read_text(encoding="utf-8"),
        tenant_id="t1",
        user_id=admin.id,
    )
    instance = workflow.start(
        db_session, tenant_id="t1", user_id=admin.id, process_model_identifier="requests/submit"
    )
    db_session.commit()
    assert [t.task_title for t in workflow.list_pending_tasks(db_session, tenant_id="t1", user_id=editor.id)] == ["Submit Request"]
    assert [
        t.task_title for t in workflow.list_pending_tasks(db_session, tenant_id="t1", user_id=submitter.id)
    ] == ["Submit Request"]

    provider = _SubmitterThinTokenProvider()
    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.get_auth_provider", lambda: provider
    )
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(
        {"sub": "kc-editor-1", "iss": issuer, "preferred_username": "editor", "exp": int(time.time()) + 3600},
        private_key,
        algorithm="RS256",
    )
    # editor comes back to t1; the request itself rewrites field_1 to t1.
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    tasks = client.get("/v1.0/tasks", headers=headers)
    assert tasks.status_code == 200
    assert [(t["task_title"], t["process_instance_id"]) for t in tasks.get_json()] == [
        ("Submit Request", instance.id)
    ]
    work_item_id = tasks.get_json()[0]["id"]
    assert client.put(f"/v1.0/tasks/{work_item_id}/claim", headers=headers, json={}).status_code == 200

    # A directory outage does not release a still-owned task.
    provider.directory_unavailable = True
    assert client.get("/v1.0/tasks", headers=headers).status_code == 503
    from m8flow_core.models.work_item import WorkItemModel

    db_session.expire_all()
    assert db_session.get(WorkItemModel, work_item_id).actual_owner_id == editor.id
    provider.directory_unavailable = False
    # Access and the claim are revoked in this tenant even with a stale full token.
    provider.removed_from_submitters = True
    tasks = client.get("/v1.0/tasks", headers=headers)
    assert tasks.status_code == 200
    assert tasks.get_json() == []
    assert client.put(f"/v1.0/tasks/{work_item_id}/claim", headers=headers, json={}).status_code == 403
    assert client.post(f"/v1.0/tasks/{work_item_id}/complete", headers=headers, json={}).status_code == 403
    from m8flow_core.models.work_item import WorkItemModel

    db_session.expire_all()
    assert db_session.get(WorkItemModel, work_item_id).actual_owner_id is None
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200
    from m8flow_core import api
    assert api.resolve_lane_assignment_id("Submitters", tenant_id="t2") in {
        group.id for group in editor.groups
    }



def _real_login(client, db_session, *, username: str, role: str, tenant_id: str):
    """What a real login syncs: the tenant role group and the YAML seed. Unlike
    ``_login_user`` there is no ``{tenant}:user`` group, which logins never sync."""
    from m8flow_backend import identity

    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session, username=username, service="https://example.test/realms/m8flow", service_id=username
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=[f"{tenant_id}:{role}"], tenant_id=tenant_id)
    identity.import_yaml(db_session, tenant_id=tenant_id)
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, {"Authorization": f"Bearer {encode_auth_token(user=user)}"}


def test_every_tenant_role_reaches_onboarding_without_a_user_group(client, db_session):
    """The m8flow.yml ``everybody`` grants (onboarding, ...) reach every
    tenant role; viewer and submitter used to get 403. Integrator still cannot
    list tasks: ``everybody`` adds only its own grants."""
    for role in ("viewer", "submitter", "integrator", "reviewer"):
        _user, headers = _real_login(client, db_session, username=f"{role}-everybody", role=role, tenant_id="t1")
        assert client.get("/v1.0/onboarding", headers=headers).status_code == 200, role
        expected_tasks = 403 if role == "integrator" else 200
        assert client.get("/v1.0/tasks", headers=headers).status_code == expected_tasks, role


def test_viewer_and_submitter_reach_onboarding_in_each_organization(client, db_session):
    """AGENTS.md multi-organization case: viewer in org-a, submitter in org-b."""
    user, headers = _real_login(client, db_session, username="multi-everybody", role="viewer", tenant_id="org-a")
    user, headers = _real_login(client, db_session, username="multi-everybody", role="submitter", tenant_id="org-b")

    for tenant_id in ("org-b", "org-a"):
        ensure_membership(db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id))
        db_session.commit()
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
        onboarding = client.get("/v1.0/onboarding", headers=headers)
        assert onboarding.status_code == 200, tenant_id
        assert onboarding.get_json()["tenant_id"] == tenant_id
        assert client.get("/v1.0/tasks", headers=headers).status_code == 200, tenant_id


def test_custom_reassignment_mapping_reaches_onboarding_and_task_review(client, db_session, monkeypatch):
    class ManagerProvider(_ThinTokenProvider):
        def verify_token(self, token):
            from dataclasses import replace

            claims = super().verify_token(token)
            return replace(claims, memberships=[
                Membership(tenant_ref=TenantRef(id="t1", alias="t1"), groups=["Finance", "manager_reassign"]),
            ])

        def list_memberships(self, *, username):
            return [
                Membership(tenant_ref=TenantRef(id="t1", alias="t1"),
                           groups=["Finance", "manager_reassign"], roles=["task-reassign"]),
            ]

    tenant = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = ensure_user(db_session, username="editor", service=ManagerProvider.issuer, service_id="kc-editor-1")
    ensure_membership(db_session, user, tenant)
    db_session.commit()
    provider = ManagerProvider()
    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", lambda: provider)
    token = jwt.encode(
        {"sub": "kc-editor-1", "iss": provider.issuer, "preferred_username": "editor", "exp": int(time.time()) + 3600},
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        algorithm="RS256",
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/m8flow/task-review?assignment=team", headers=headers).status_code == 200
    checked = client.post("/v1.0/permissions-check", headers=headers, json={
        "requests_to_check": {"/m8flow/task-review-access": ["GET"]},
    })
    assert checked.get_json()["results"]["/m8flow/task-review-access"]["GET"] is True
    db_session.expire_all()
    assert "t1:task-reassign" in {group.identifier for group in user.groups}
