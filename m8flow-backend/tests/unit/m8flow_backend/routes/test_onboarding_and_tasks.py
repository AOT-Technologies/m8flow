# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.authorization import allow_uri
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable
from m8flow_backend.integrations.auth.base.models import Membership, TenantRef, VerifiedClaims
from m8flow_backend.integrations.auth.base.roles import SUPER_ADMIN_ROLE
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME, TENANT_SELECTION_HEADER_NAME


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

    def list_memberships(self, *, username: str) -> list[Membership]:
        del username
        return [
            Membership(tenant_ref=TenantRef(id="t1", alias="t1"), roles=["editor"], groups=["Submitters"]),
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
    assert workflow.list_pending_tasks(db_session, tenant_id="t1", user_id=editor.id) == []
    assert [
        t.task_title for t in workflow.list_pending_tasks(db_session, tenant_id="t1", user_id=submitter.id)
    ] == ["Submit Request"]

    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.get_auth_provider", lambda: _SubmitterThinTokenProvider()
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


class _LaneDirectoryProvider(_ThinTokenProvider):
    """The token names both organizations; the directory knows the lane groups."""

    def __init__(self):
        self.groups = {"t1": ["Submitters"], "t2": ["Submitters"]}
        self.token = {"groups": [], "roles_complete": False}
        self.token_tenants = ["t1", "t2"]
        self.active_tenant = None
        self.down = False
        self.lookups = 0

    def verify_token(self, token: str) -> VerifiedClaims:
        return replace(
            super().verify_token(token),
            memberships=[Membership(tenant_ref=TenantRef(id=t, alias=t), **self.token) for t in self.token_tenants],
            active_tenant_ref=TenantRef(id=self.active_tenant) if self.active_tenant else None,
        )

    def list_memberships(self, *, username: str) -> list[Membership]:
        del username
        self.lookups += 1
        if self.down:
            raise ProviderUnavailable("directory is down")
        return [
            Membership(tenant_ref=TenantRef(id=t, alias=t), roles=["editor"], groups=groups, roles_complete=True)
            for t, groups in self.groups.items()
        ]

    def default_tenant_ref(self) -> TenantRef:
        return TenantRef(alias="m8flow")


@pytest.fixture
def lane_member(client, db_session, monkeypatch, tmp_path):
    """``editor`` holds one open Submitters task in each of two organizations."""
    from m8flow_core.services.authorization import ensure_v1_role

    from m8flow_backend import catalog, workflow

    provider = _LaneDirectoryProvider()
    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", lambda: provider)
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    editor = ensure_user(db_session, username="editor", service=provider.issuer, service_id="kc-editor-1")
    token = jwt.encode(
        {"sub": "kc-editor-1", "iss": provider.issuer, "exp": int(time.time()) + 3600},
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        algorithm="RS256",
    )

    def start(tenant_id: str) -> None:
        workflow.start(
            db_session, tenant_id=tenant_id, user_id=owners[tenant_id], process_model_identifier="requests/submit"
        )
        db_session.commit()

    def tasks(cookie: str | None, header: str | None = None) -> int:
        client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
        if cookie:
            client.set_cookie(SELECTED_TENANT_COOKIE_NAME, cookie)
        headers = {"Authorization": f"Bearer {token}"}
        if header:
            headers[TENANT_SELECTION_HEADER_NAME] = header
        assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
        response = client.get("/v1.0/tasks", headers=headers)
        assert response.status_code == 200
        db_session.expire_all()
        return len(response.get_json())

    owners = {}
    for tenant_id in ("t1", "t2"):
        tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
        ensure_membership(db_session, editor, tenant)
        owner = ensure_user(db_session, username=f"admin-{tenant_id}", service="s", service_id=f"admin-{tenant_id}")
        ensure_membership(db_session, owner, tenant)
        sync_groups(db_session, user=owner, group_identifiers=[f"{tenant_id}:admin"], tenant_id=tenant_id)
        ensure_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(owner.id,))
        owners[tenant_id] = owner.id
        catalog.save(
            db_session,
            path="requests/submit",
            xml=SUBMITTERS_LANE_BPMN.read_text(encoding="utf-8"),
            tenant_id=tenant_id,
            user_id=owner.id,
        )
        start(tenant_id)
        assert tasks(tenant_id) == 1
    return SimpleNamespace(
        provider=provider, tasks=tasks, start=start, user_id=editor.id, headers={"Authorization": f"Bearer {token}"}
    )


@pytest.mark.parametrize("remaining", [["Designers"], []])
def test_leaving_a_directory_group_removes_lane_access_in_that_organization_only(lane_member, remaining):
    lane_member.provider.groups["t1"] = remaining
    lane_member.start("t1")

    assert lane_member.tasks("t1") == 0
    assert lane_member.tasks("t2") == 1

    # Rejoining restores the tasks that are still open.
    lane_member.provider.groups["t1"] = ["Submitters"]
    assert lane_member.tasks("t1") == 2


@pytest.mark.parametrize("roles_complete", [False, True])
def test_an_unreachable_directory_never_removes_lane_access(lane_member, roles_complete):
    lane_member.provider.down = True
    lane_member.provider.token["roles_complete"] = roles_complete

    assert lane_member.tasks("t1") == 1


def _groups_in(db_session, user_id: int, tenant_id: str) -> set[str]:
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    db_session.rollback()
    names = db_session.query(GroupModel.identifier).join(UserGroupAssignmentModel).filter_by(user_id=user_id)
    return {name for (name,) in names if name.startswith(f"{tenant_id}:")}


@pytest.mark.parametrize(
    ("token_tenants", "still_in"),
    [
        pytest.param(["t1", "t2"], ["t2"], id="old token still names it"),
        pytest.param(["t2"], ["t2"], id="new token names another"),
        pytest.param([], [], id="it was the only one"),
        pytest.param(["new-org"], ["new-org"], id="other organization has no tenant row yet"),
    ],
)
def test_leaving_the_organization_removes_all_access(lane_member, client, db_session, token_tenants, still_in):
    provider = lane_member.provider
    provider.token_tenants = token_tenants
    provider.groups = {tenant: ["Submitters"] for tenant in still_in}

    provider.down = True
    assert lane_member.tasks("t1") == 1  # an outage proves nothing
    assert "t1:editor" in _groups_in(db_session, lane_member.user_id, "t1")

    provider.down = False
    for path in ("tasks", "onboarding", "process-models", "process-instances"):
        response = client.get(f"/v1.0/{path}", headers=lane_member.headers)
        assert (response.status_code, response.get_json()["error_code"]) == (400, "tenant_override_forbidden"), path
        # The refused request is rolled back, but the removal must stay.
        assert _groups_in(db_session, lane_member.user_id, "t1") == set()
    assert "t2:editor" in _groups_in(db_session, lane_member.user_id, "t2")

    # Rejoining gives the access back.
    provider.token_tenants = ["t1"]
    provider.groups = {"t1": ["Submitters"]}
    assert lane_member.tasks("t1") == 1


@pytest.mark.parametrize("header", [None, "t1"])
def test_an_old_token_cannot_reopen_the_organization_without_the_cookie(lane_member, client, header):
    lane_member.provider.active_tenant = None if header else "t1"
    lane_member.provider.groups = {"t2": ["Submitters"]}
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    headers = {**lane_member.headers, **({TENANT_SELECTION_HEADER_NAME: header} if header else {})}

    assert client.get("/v1.0/onboarding", headers=headers).status_code == 400


def test_a_service_account_keeps_the_role_it_was_given_in_m8flow(lane_member, client, db_session, monkeypatch):
    """Service accounts belong to no organization, so an empty answer doesn't mean they left."""
    provider = lane_member.provider
    provider.token_tenants, provider.groups = [], {}
    verify = provider.verify_token
    monkeypatch.setattr(
        provider, "verify_token", lambda token: replace(verify(token), username="service-account-reports")
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    assert client.get("/v1.0/onboarding", headers=lane_member.headers).status_code == 200
    assert "t1:editor" in _groups_in(db_session, lane_member.user_id, "t1")


def test_a_role_from_a_custom_group_is_kept(lane_member, client, db_session, monkeypatch):
    """The directory names the group, but only member management knows the role it maps to."""
    from m8flow_backend.auth import adapters

    membership = Membership(tenant_ref=TenantRef(id="t1", alias="t1"), groups=["Auditors"], roles_complete=True)
    monkeypatch.setattr(adapters.ProviderDirectory, "list_memberships", lambda _self, username: [membership])

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    assert client.get("/v1.0/onboarding", headers=lane_member.headers).status_code == 200
    assert "t1:editor" in _groups_in(db_session, lane_member.user_id, "t1")


def test_an_old_token_does_not_give_a_lane_back_while_the_directory_is_down(lane_member):
    lane_member.provider.token["groups"] = ["Submitters"]
    lane_member.provider.groups["t1"] = []
    assert lane_member.tasks("t1") == 0

    lane_member.provider.down = True
    assert lane_member.tasks("t1") == 0


def test_a_request_without_the_tenant_cookie_asks_the_directory_once(lane_member):
    """Authentication syncs the default tenant, then binding syncs the real one."""
    lane_member.provider.lookups = 0
    assert lane_member.tasks(None, "t1") == 1
    assert lane_member.provider.lookups == 2  # tasks() sends two requests


def test_groups_in_an_old_token_do_not_keep_lane_access(lane_member):
    lane_member.provider.token["groups"] = ["Submitters"]
    lane_member.provider.groups["t1"] = []

    assert lane_member.tasks("t1") == 0


@pytest.mark.parametrize(
    ("cookie", "header", "token_tenant"),
    [("t1", None, None), (None, None, "t1"), (None, "t1", None)],
)
def test_lane_access_follows_the_tenant_the_request_acts_in(lane_member, cookie, header, token_tenant):
    """Without the cookie the tenant comes from the token or the header."""
    lane_member.provider.active_tenant = token_tenant
    assert lane_member.tasks(cookie, header) == 1

    lane_member.provider.groups["t1"] = []
    assert lane_member.tasks(cookie, header) == 0


def test_a_claimed_task_stays_with_a_removed_member_until_released(lane_member, db_session):
    from m8flow_core.models.work_item import WorkItemModel

    claimed = db_session.query(WorkItemModel).filter_by(m8f_tenant_id="t1").one()
    claimed.actual_owner_id = lane_member.user_id
    db_session.commit()
    lane_member.provider.groups["t1"] = []
    assert lane_member.tasks("t1") == 1

    claimed.actual_owner_id = None
    db_session.commit()
    assert lane_member.tasks("t1") == 0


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


@pytest.mark.parametrize("path", ["onboarding", "tasks", "process-models", "process-instances"])
def test_the_cookie_cannot_open_a_tenant_the_user_never_joined(lane_member, client, db_session, path):
    ensure_tenant(db_session, tenant_id="t9", slug="t9")
    db_session.commit()
    lane_member.provider.token_tenants = ["t2"]
    lane_member.provider.active_tenant = "t2"
    lane_member.provider.groups = {"t2": ["Submitters"]}
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t9")

    response = client.get(f"/v1.0/{path}", headers=lane_member.headers)

    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_override_forbidden"


def test_a_resource_named_like_the_sign_in_callback_is_not_exempt(lane_member, client, db_session):
    ensure_tenant(db_session, tenant_id="t9", slug="t9")
    db_session.commit()
    lane_member.provider.active_tenant = "t2"
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t9")

    response = client.put(
        "/v1.0/m8flow/process-models/requests:submit/fact-sources/login_return",
        json={"connector": "http/GetRequest", "valuePath": "x", "intervalSeconds": 60},
        headers=lane_member.headers,
    )

    assert (response.status_code, response.get_json()["error_code"]) == (400, "tenant_override_forbidden")
