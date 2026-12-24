# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for tenant_role_service.py's own internals.

The auth-provider audit found zero existing test
exercised this file's actual Keycloak-calling logic -- the only other test
file (test_tenant_role_controller.py) mocks these functions away entirely to
test route-level RBAC. This file closes that gap: it mocks Keycloak at the
HTTP/admin-client boundary, the way test_groups.py/test_tenants.py/
test_directory.py already do for the adapter itself, and exercises the three
top-level read entry points end to end -- including the pagination loop and
the ThreadPoolExecutor fan-out with more than one item, both called out by
the audit as needing coverage before the drain  touches them.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from m8flow_backend.errors import ApiError
from m8flow_backend.integrations.auth.base.models import Group
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus
from m8flow_backend.integrations.auth.keycloak.settings import reset_keycloak_settings
from m8flow_backend.services import tenant_role_service as roles

REALM_URL = "http://keycloak.internal/admin/realms/m8flow"
ORGS_URL = f"{REALM_URL}/organizations"
ORG_URL = f"{ORGS_URL}/org-1"
GROUPS_URL = f"{ORG_URL}/groups"
MEMBERS_URL = f"{ORG_URL}/members"
USERS_URL = f"{REALM_URL}/users"


class _FakeResponse:
    def __init__(self, payload: Any = None, status_code: int = 200, headers: dict[str, str] | None = None):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        self.text = ""

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = requests.HTTPError(f"http {self.status_code}")
            error.response = self
            raise error

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _tenant_role_service_http(monkeypatch):
    from m8flow_backend.integrations.auth.keycloak.client_auth import reset_master_admin_token_cache

    monkeypatch.setenv("KEYCLOAK_URL", "http://keycloak.internal")
    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.keycloak.admin_client.fetch_master_admin_token",
        lambda: "admin-token",
    )
    # tenant_role_service.py no longer imports fetch_master_admin_token at all
    #  -- the admin_client patch above is the only one
    # needed now; every Keycloak call goes through the cached capability
    # surface instead of a raw admin token passed by hand.
    reset_keycloak_settings()
    reset_master_admin_token_cache()
    yield
    reset_keycloak_settings()
    reset_master_admin_token_cache()


def _seed_tenant(db_session, *, tenant_id: str = "org-1", slug: str = "acme") -> M8flowTenantModel:
    now = int(time.time())
    tenant = M8flowTenantModel(
        id=tenant_id,
        slug=slug,
        name="Acme",
        status=TenantStatus.ACTIVE.value,
        created_at=datetime.fromtimestamp(now, timezone.utc),
        updated_at=datetime.fromtimestamp(now, timezone.utc),
    )
    db_session.add(tenant)
    db_session.commit()
    return tenant


def _org() -> dict[str, Any]:
    return {"id": "org-1", "alias": "acme", "name": "Acme"}


def _administrators() -> dict[str, Any]:
    # No explicit role-mapping attributes -- relies on the same Keycloak-name
    # fallback test_groups.py's test_tenant_roles_for_organization_group_hides_keycloak_names
    # already pins ("Administrators" -> tenant-admin), so this fixture doesn't
    # need to hand-construct attribute payloads.
    return {"id": "g-admin", "name": "Administrators", "path": "/Administrators"}


def _designers() -> dict[str, Any]:
    return {"id": "g-designers", "name": "Designers", "path": "/Designers"}


def _ada() -> dict[str, Any]:
    return {"id": "u-ada", "username": "ada", "email": "ada@example.com", "firstName": "Ada", "lastName": "L"}


def _bob() -> dict[str, Any]:
    return {"id": "u-bob", "username": "bob", "email": "bob@example.com", "firstName": "Bob", "lastName": "R"}


def _carol() -> dict[str, Any]:
    return {"id": "u-carol", "username": "carol", "email": "carol@example.com"}


def test_assignment_integrity_fallback_only_accepts_assignment_unique_constraint():
    expected = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="user_group_assignment_unique")),
    )
    legacy_expected = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="user_group_assignment__unique")),
    )
    unrelated = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="some_other_constraint")),
    )
    sqlite_without_constraint_name = IntegrityError(
        "INSERT",
        {},
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: user_group_assignment.user_id, "
            "user_group_assignment.group_id"
        ),
    )
    sqlite_near_miss = IntegrityError(
        "INSERT",
        {},
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: other_table.user_id, other_table.group_id"
        ),
    )
    class _PostgresDuplicate:
        pgcode = "23505"
        diag = SimpleNamespace(constraint_name=None)

        def __str__(self):
            return "duplicate key value violates unique constraint: Key (user_id, group_id)=(1, 5) already exists."

    postgres_without_constraint_name = IntegrityError("INSERT", {}, _PostgresDuplicate())

    class _PostgresNearMiss:
        pgcode = "23505"
        diag = SimpleNamespace(constraint_name=None)

        def __str__(self):
            return "duplicate key value violates unique constraint: Key (email, group_id)=(x, 5) already exists."

    postgres_near_miss = IntegrityError("INSERT", {}, _PostgresNearMiss())

    assert roles._is_expected_local_assignment_integrity_error(expected) is True
    assert roles._is_expected_local_assignment_integrity_error(legacy_expected) is True
    assert roles._is_expected_local_assignment_integrity_error(sqlite_without_constraint_name) is True
    assert roles._is_expected_local_assignment_integrity_error(postgres_without_constraint_name) is True
    assert roles._is_expected_local_assignment_integrity_error(unrelated) is False
    assert roles._is_expected_local_assignment_integrity_error(sqlite_near_miss) is False
    assert roles._is_expected_local_assignment_integrity_error(postgres_near_miss) is False


def test_duplicate_assignment_path_keeps_outer_transaction_usable(monkeypatch, app, db_session):
    from flask import g

    expected = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="user_group_assignment_unique")),
    )
    existing_assignment = object()
    query_calls = 0

    class _RaceQuery:
        def first(self):
            nonlocal query_calls
            query_calls += 1
            return None if query_calls == 1 else existing_assignment

    def fake_assignment_query(*_args):
        return _RaceQuery()

    original_add = db_session.add
    original_flush = db_session.flush

    def fail_flush():
        raise expected

    monkeypatch.setattr(roles, "_local_assignment_query", fake_assignment_query)
    monkeypatch.setattr(db_session, "add", lambda _instance: None)
    monkeypatch.setattr(db_session, "flush", fail_flush)

    with app.test_request_context("/"):
        g.db_session = db_session
        db_session.rollback()
        with db_session.begin():
            assert roles._ensure_local_assignment(
                SimpleNamespace(id=1),
                SimpleNamespace(id=5),
                "org-1",
            ) is False
            assert db_session.execute(text("SELECT 1")).scalar_one() == 1

            # Let the outer transaction commit normally after proving that
            # the nested IntegrityError did not poison the session.
            monkeypatch.setattr(db_session, "add", original_add)
            monkeypatch.setattr(db_session, "flush", original_flush)


def test_list_tenant_members_with_roles_maps_group_membership_to_roles(monkeypatch, db_session):
    """End-to-end: org lookup, member search, full-representation group list,
    and the per-member group-lookup fan-out (>1 member -> ThreadPoolExecutor),
    landing on the correct neutral role per member."""
    _seed_tenant(db_session)

    def fake_get(url, params=None, headers=None, timeout=None):
        if url == ORG_URL:
            return _FakeResponse(_org())
        if url == MEMBERS_URL:
            return _FakeResponse([_ada(), _bob()])
        if url == GROUPS_URL:
            return _FakeResponse([_administrators(), _designers()])
        if url == USERS_URL:
            # list_member_groups (the neutral capability) resolves
            # username -> Keycloak user id itself before listing that user's
            # groups -- a lookup the old raw member_id-keyed helpers never
            # needed to make.
            username = (params or {}).get("username")
            by_username = {"ada": _ada(), "bob": _bob()}
            match = by_username.get(username)
            return _FakeResponse([match] if match else [])
        if url == f"{ORG_URL}/members/u-ada/groups":
            return _FakeResponse([_administrators()])
        if url == f"{ORG_URL}/members/u-bob/groups":
            return _FakeResponse([_designers()])
        if url == f"{GROUPS_URL}/g-admin":
            return _FakeResponse(_administrators())
        if url == f"{GROUPS_URL}/g-designers":
            return _FakeResponse(_designers())
        raise AssertionError(url)

    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.admin_client.requests.get", fake_get)

    members = roles.list_tenant_members_with_roles("org-1")

    by_username = {member["username"]: member for member in members}
    assert by_username["ada"]["roles"] == ["tenant-admin"]
    assert by_username["bob"]["roles"] == ["editor"]
    assert {g["name"] for g in by_username["ada"]["groups"]} == {"Administrators"}


def test_list_tenant_groups_with_members_lists_members_per_group(monkeypatch, db_session):
    """End-to-end: full-representation group list, then the per-group
    member-lookup fan-out (>1 group -> ThreadPoolExecutor)."""
    _seed_tenant(db_session)

    def fake_get(url, params=None, headers=None, timeout=None):
        if url == ORG_URL:
            return _FakeResponse(_org())
        if url == GROUPS_URL:
            return _FakeResponse([_administrators(), _designers()])
        if url == f"{GROUPS_URL}/g-admin/members":
            return _FakeResponse([_ada()])
        if url == f"{GROUPS_URL}/g-designers/members":
            return _FakeResponse([_bob()])
        if url == f"{GROUPS_URL}/g-admin":
            return _FakeResponse(_administrators())
        if url == f"{GROUPS_URL}/g-designers":
            return _FakeResponse(_designers())
        raise AssertionError(url)

    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.admin_client.requests.get", fake_get)

    groups = roles.list_tenant_groups_with_members("org-1")

    by_name = {group["name"]: group for group in groups}
    assert by_name["Administrators"]["mapped_roles"] == ["tenant-admin"]
    assert [m["username"] for m in by_name["Administrators"]["members"]] == ["ada"]
    assert by_name["Designers"]["mapped_roles"] == ["editor"]
    assert [m["username"] for m in by_name["Designers"]["members"]] == ["bob"]


def test_list_available_tenant_users_excludes_existing_members(monkeypatch, db_session):
    """End-to-end: the manual realm-wide pagination loop, and the per-username
    existing-membership fan-out (>1 candidate -> ThreadPoolExecutor), correctly
    excluding users who are already org members."""
    _seed_tenant(db_session)

    def fake_get(url, params=None, headers=None, timeout=None):
        if url == ORG_URL:
            return _FakeResponse(_org())
        if url == USERS_URL:
            return _FakeResponse([_ada(), _bob(), _carol()])
        if url == MEMBERS_URL:
            search = (params or {}).get("search")
            if search == "ada":
                return _FakeResponse([_ada()])
            if search == "bob":
                return _FakeResponse([_bob()])
            if search == "carol":
                return _FakeResponse([])
            raise AssertionError(f"unexpected members search: {params}")
        raise AssertionError(url)

    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.admin_client.requests.get", fake_get)

    available = roles.list_available_tenant_users("org-1")

    assert [user["username"] for user in available] == ["carol"]


def test_add_tenant_member_assigns_roles_via_capability(app, monkeypatch, db_session):
    """The `roles=` parameter added to add_tenant_member  maps each neutral role to its group via the
    same assign_roles capability assign_tenant_role already uses, so a
    caller with roles in hand (tenant_invitation_service.accept_invitation)
    never builds Keycloak group names by hand."""
    from flask import g

    _seed_tenant(db_session)
    put_urls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        if url == ORG_URL:
            return _FakeResponse(_org())
        if url == MEMBERS_URL:
            return _FakeResponse([_ada()])
        if url == USERS_URL:
            return _FakeResponse([_ada()])
        if url == GROUPS_URL:
            return _FakeResponse([_designers()])
        if url == f"{ORG_URL}/members/u-ada/groups":
            return _FakeResponse([_designers()])
        raise AssertionError(url)

    def fake_put(url, json=None, headers=None, timeout=None):
        put_urls.append(url)
        return _FakeResponse({}, status_code=204)

    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.admin_client.requests.get", fake_get)
    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.admin_client.requests.put", fake_put)

    with app.test_request_context("/"):
        g.db_session = db_session
        member = roles.add_tenant_member("org-1", username="ada", roles=["editor"])

    assert put_urls == [f"{GROUPS_URL}/g-designers/members/u-ada"]
    assert member["username"] == "ada"
    assert member["roles"] == ["editor"]


def test_master_admin_token_is_cached_across_calls(monkeypatch):
    """The audit's caching fix: fetch_master_admin_token() must not re-hit
    Keycloak on every call within its TTL -- this is what lets the drain route
    everything through capability calls without an admin-token-per-call
    performance regression."""
    from m8flow_backend.integrations.auth.keycloak import client_auth

    client_auth.reset_master_admin_token_cache()
    calls = {"count": 0}

    def fake_post(url, data=None, headers=None, timeout=None):
        calls["count"] += 1
        return _FakeResponse({"access_token": f"token-{calls['count']}", "expires_in": 60}, status_code=200)

    monkeypatch.setattr("m8flow_backend.integrations.auth.keycloak.client_auth.requests.post", fake_post)
    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.keycloak.client_auth.keycloak_admin_password",
        lambda: "admin-pw",
    )
    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.keycloak.client_auth.keycloak_admin_user",
        lambda: "admin",
    )

    first = client_auth.fetch_master_admin_token()
    second = client_auth.fetch_master_admin_token()

    assert first == second == "token-1"
    assert calls["count"] == 1
    client_auth.reset_master_admin_token_cache()


class _FakeDirectoryAdmin:
    """Capability stand-in for create_tenant_group's Keycloak seams.

    ``applied_roles`` is what the directory actually kept, so a test can make
    ``set_group_roles`` silently drop a role -- the case that shipped a
    role-less group behind a 201.
    """

    def __init__(self, *, applied_roles: list[str] | None = None):
        self.applied_roles = applied_roles
        self.set_group_roles_calls: list[list[str]] = []
        self.created_identifiers: list[str] = []

    def create_group(self, tenant_ref, *, identifier):
        self.created_identifiers.append(identifier)
        return Group(identifier=identifier, tenant_ref=tenant_ref, path=f"/{identifier}")

    def set_group_roles(self, group, *, roles):
        self.set_group_roles_calls.append(list(roles))
        if self.applied_roles is None:
            self.applied_roles = list(roles)
        return group

    def list_groups(self, tenant_ref):
        return [
            Group(identifier=identifier, tenant_ref=tenant_ref, path=f"/{identifier}")
            for identifier in self.created_identifiers
        ]

    def roles_for_group(self, group):
        return list(self.applied_roles or [])

    def list_group_members(self, group):
        return []


@pytest.fixture
def _create_group_seams(monkeypatch, db_session):
    tenant = _seed_tenant(db_session)
    monkeypatch.setattr(roles, "_organization_for_tenant", lambda tenant_id: (tenant, "org-1"))
    monkeypatch.setattr(roles, "_organization_group_name_lookup", lambda tenant_ref: {})

    def _install(directory):
        monkeypatch.setattr(roles, "_directory_admin", lambda: directory)
        return directory

    return _install


def test_create_tenant_group_maps_requested_roles_in_the_same_call(_create_group_seams):
    """Roles arrive with the create, so the group is never briefly role-less."""
    directory = _create_group_seams(_FakeDirectoryAdmin())

    group = roles.create_tenant_group("org-1", "QA Reviewers", roles=["viewer", "reviewer"])

    assert directory.created_identifiers == ["QA Reviewers"]
    # Normalized: de-duplicated and sorted, so the write is deterministic.
    assert directory.set_group_roles_calls == [["reviewer", "viewer"]]
    assert group["mapped_roles"] == ["reviewer", "viewer"]


def test_create_tenant_group_reads_only_the_new_groups_roles(_create_group_seams, monkeypatch):
    """No org-wide role fetch: one Admin API call per tenant group is wasted on a create."""
    _create_group_seams(_FakeDirectoryAdmin())

    def _fail(*_a, **_k):
        raise AssertionError("create_tenant_group must not fetch every group's roles")

    monkeypatch.setattr(roles, "_organization_group_role_lookup", _fail)

    group = roles.create_tenant_group("org-1", "QA Reviewers", roles=["reviewer"])

    assert group["mapped_roles"] == ["reviewer"]


def test_create_tenant_group_without_roles_skips_the_role_write(_create_group_seams):
    directory = _create_group_seams(_FakeDirectoryAdmin())
    assert directory.set_group_roles_calls == []

    group = roles.create_tenant_group("org-1", "QA Reviewers")

    assert directory.set_group_roles_calls == []
    assert group["mapped_roles"] == []


def test_create_tenant_group_rejects_an_unsupported_role_before_creating(_create_group_seams):
    """Validation precedes the create, so a bad role leaves no group behind."""
    directory = _create_group_seams(_FakeDirectoryAdmin())

    with pytest.raises(ApiError) as excinfo:
        roles.create_tenant_group("org-1", "QA Reviewers", roles=["wizard"])

    assert excinfo.value.status_code == 400
    assert directory.created_identifiers == []


def test_create_tenant_group_reports_roles_the_directory_did_not_apply(_create_group_seams):
    """A 201 carrying empty mapped_roles is the silent failure this guards."""
    _create_group_seams(_FakeDirectoryAdmin(applied_roles=[]))

    with pytest.raises(ApiError) as excinfo:
        roles.create_tenant_group("org-1", "QA Reviewers", roles=["reviewer"])

    assert excinfo.value.status_code == 502
    assert excinfo.value.error_code == "group_roles_not_applied"
    assert "reviewer" in excinfo.value.message


def test_group_role_grant_and_revoke_are_idempotent(_create_group_seams, monkeypatch):
    """The designer's roles dialog diffs against the group list as loaded, so a
    stale list can grant a role the group already has or revoke one it lacks.
    Both must be no-op successes, not errors the user sees as a failed save."""
    directory = _create_group_seams(_FakeDirectoryAdmin(applied_roles=["reviewer"]))
    directory.created_identifiers.append("QA Reviewers")
    monkeypatch.setattr(
        roles,
        "_organization_group_name_lookup",
        lambda tenant_ref: {"qa reviewers": "QA Reviewers"},
    )

    granted = roles.assign_tenant_group_role("org-1", "QA Reviewers", "reviewer")
    revoked = roles.remove_tenant_group_role("org-1", "QA Reviewers", "viewer")

    assert directory.set_group_roles_calls == [["reviewer"], ["reviewer"]]
    assert granted["mapped_roles"] == revoked["mapped_roles"] == ["reviewer"]


_LANES_BPMN = b"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="p">
    <bpmn:laneSet id="ls">
      <bpmn:lane id="l0" />
      <bpmn:lane id="l1" name="Approvers, finance" />
      <bpmn:lane id="l2" name=" Ghost ,Approvers" />
    </bpmn:laneSet>
  </bpmn:process>
</bpmn:definitions>"""


def _stub_directory(monkeypatch, groups, members=()):
    monkeypatch.setattr(roles, "_organization_for_tenant", lambda tenant_id: (None, "org-1"))
    directory = SimpleNamespace(
        list_groups=lambda tenant_ref: [Group(identifier=g) for g in groups],
        list_members=lambda *, tenant_ref, query, limit: [
            member for member in members if query in f"{member.username} {member.email}".casefold()
        ],
    )
    monkeypatch.setattr(roles, "_directory_admin", lambda: directory)


def test_unknown_lane_groups_lists_lane_parts_with_no_directory_group(monkeypatch):
    _stub_directory(monkeypatch, ["Approvers", "/org/Finance"])

    assert roles.unknown_lane_groups("t1", _LANES_BPMN) == ["Ghost"]


def test_unknown_lane_groups_skips_whole_name_groups_and_tenant_users(monkeypatch):
    bpmn = b"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="p">
    <bpmn:laneSet id="ls">
      <bpmn:lane id="l1" name="Legal, Risk" />
      <bpmn:lane id="l2" name="Approvers, Bob" />
      <bpmn:lane id="l3" name="Approvers, carol@example.com, Ghost" />
    </bpmn:laneSet>
  </bpmn:process>
</bpmn:definitions>"""
    members = [
        SimpleNamespace(username="bob", email="bob@example.com"),
        SimpleNamespace(username="carol", email="carol@example.com"),
        SimpleNamespace(username="ghostwriter", email=None),
    ]
    _stub_directory(monkeypatch, ["Approvers", "Legal, Risk"], members)

    assert roles.unknown_lane_groups("t1", bpmn) == ["Ghost"]


def test_sample_multi_group_lanes_reports_only_the_unknown_name(monkeypatch):
    sample = Path(__file__).parents[3] / "fixtures" / "multi_group_lanes.bpmn"
    _stub_directory(
        monkeypatch,
        ["Approvers", "Finance", "Legal, Risk", "Billing: West"],
        [SimpleNamespace(username="bob", email="bob@example.com")],
    )

    assert roles.unknown_lane_groups("t1", sample.read_bytes()) == ["ghost"]


def test_unknown_lane_groups_skips_the_directory_without_named_lanes(monkeypatch):
    def boom():
        raise AssertionError("directory must not be called")

    monkeypatch.setattr(roles, "_directory_admin", boom)
    monkeypatch.setattr(roles, "_organization_for_tenant", lambda tenant_id: boom())
    bpmn = b"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="p"><bpmn:laneSet id="ls"><bpmn:lane id="l0" /></bpmn:laneSet></bpmn:process>
</bpmn:definitions>"""

    assert roles.unknown_lane_groups("t1", bpmn) == []


def test_unknown_lane_groups_is_empty_when_the_directory_fails(monkeypatch, caplog):
    def boom(tenant_id):
        raise ApiError("organization_not_found", "missing\nforged error", 404)

    monkeypatch.setattr(roles, "_organization_for_tenant", boom)

    assert roles.unknown_lane_groups("t1\r\nforged log", _LANES_BPMN) == []
    records = [record for record in caplog.records if record.name == roles.__name__]
    assert [record.getMessage() for record in records] == ["Lane group check skipped for tenant t1forged log"]
    assert records[0].exc_info is None
