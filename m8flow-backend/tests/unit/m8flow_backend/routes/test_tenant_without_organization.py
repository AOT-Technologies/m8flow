# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""A registered tenant whose Keycloak organization does not exist (yet)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from m8flow_backend.errors import ApiError
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, TenantNotFound, UserNotFound
from m8flow_backend.integrations.auth.base.models import IssuerRef
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel
from m8flow_backend.models.tenant_invitation import M8flowTenantInvitationModel, TenantInvitationStatus
from m8flow_backend.routes import keycloak_controller
from m8flow_backend.services import tenant_invitation_service, tenant_role_service
from m8flow_backend.workflow import task_assignment
from tests.unit.m8flow_backend.routes.test_tenant_registry_reads import _headers, _provision
from tests.unit.m8flow_backend.routes.test_tenant_role_controller import _MEMBER_GROUP_OPS

TENANT = "/v1.0/m8flow/tenants/t1"
INVITATIONS = f"{TENANT}/invitations"
INVITE = {"email": "new@example.test", "roles": ["editor"]}


class _Directory:
    """Keycloak knows neither the organization nor the user."""

    def __init__(self):
        self.organization_exists = False
        self.down = False
        self.created_users: list[str] = []
        self.directory_admin = self

    def __getattr__(self, name):
        def call(*_args, **_kwargs):
            raise TenantNotFound("t1")

        return call

    def get_tenant(self, ref):
        if self.down:
            raise ProviderUnavailable("internal-host refused")
        if not self.organization_exists:
            raise TenantNotFound("t1")
        return SimpleNamespace(ref=ref)

    def get_user(self, **_kwargs):
        raise UserNotFound("no such user")

    def create_user(self, *, username, **_kwargs):
        self.created_users.append(username)

    def default_issuer(self):
        return IssuerRef(value="m8flow")


@pytest.fixture
def directory(monkeypatch):
    provider = _Directory()
    monkeypatch.setattr(tenant_role_service, "_directory_admin", lambda: provider)
    for module in (tenant_invitation_service, keycloak_controller, task_assignment):
        monkeypatch.setattr(module, "get_auth_provider", lambda: provider)
    monkeypatch.setattr(tenant_invitation_service, "send_email", lambda *_a, **_k: False)
    return provider


@pytest.fixture
def headers(client, db_session, directory):
    _provision(db_session, username="owner", groups=["t1:editor"])
    return _headers(client, _provision(db_session, username="root", groups=["super-admin"]))


def _assert_not_set_up(response):
    body = response.get_json()
    assert (response.status_code, body["error_code"]) == (404, "organization_not_found")
    assert "is not set up in Keycloak" in body["message"]


@pytest.mark.parametrize(("method", "path", "body", "_status"), _MEMBER_GROUP_OPS)
def test_member_group_and_role_requests_say_so(client, headers, method, path, body, _status):
    _assert_not_set_up(getattr(client, method.lower())(path.format(tid="t1"), headers=headers, **({"json": body} if body else {})))


def test_rename_says_so_and_keeps_the_name(client, db_session, headers):
    before = db_session.get(M8flowTenantModel, "t1").name

    _assert_not_set_up(client.put(TENANT, json={"name": "New Name"}, headers=headers))

    db_session.expire_all()
    assert db_session.get(M8flowTenantModel, "t1").name == before


@pytest.mark.parametrize(
    "call",
    [
        lambda session, task, actor: task_assignment.assignee_choices(
            session, task=task, actor=actor, group_key=None, query=""
        ),
        lambda session, task, actor: task_assignment._resolve_assignee(
            session, task, actor, {"group": "g", "username": "u", "subject": "s"}
        ),
        lambda session, task, actor: task_assignment._verify_takeover_group(session, task, actor),
    ],
    ids=["choices", "reassign", "take-over"],
)
def test_task_assignment_says_so(db_session, headers, call):
    del headers
    task = SimpleNamespace(m8f_tenant_id="t1", lane_assignment=None)
    actor = SimpleNamespace(groups=[], service_id="owner", id=1)

    with pytest.raises(ApiError, match="is not set up in Keycloak") as error:
        call(db_session, task, actor)
    assert error.value.status_code == 404


def test_invitation_cannot_be_sent(client, db_session, headers):
    _assert_not_set_up(client.post(INVITATIONS, json=INVITE, headers=headers))
    assert db_session.query(M8flowTenantInvitationModel).count() == 0


def test_invitation_cannot_be_resent_or_accepted(client, db_session, headers, directory):
    directory.organization_exists = True
    created = client.post(INVITATIONS, json=INVITE, headers=headers)
    assert created.status_code == 201
    invitation = created.get_json()["invitation"]
    token = invitation["invitation_link"].split("token=")[1]
    directory.organization_exists = False

    _assert_not_set_up(client.post(f"{INVITATIONS}/{invitation['id']}/resend", headers=headers))
    _assert_not_set_up(
        client.post("/v1.0/m8flow/invitations/accept", json={"token": token, "password": "a-test-password"})
    )

    assert directory.created_users == []
    db_session.expire_all()
    row = db_session.query(M8flowTenantInvitationModel).one()
    assert row.status == TenantInvitationStatus.PENDING


def test_a_keycloak_outage_is_not_reported_as_missing(client, headers, directory):
    directory.down = True

    response = client.post(INVITATIONS, json=INVITE, headers=headers)

    assert (response.status_code, response.get_json()["error_code"]) == (503, "directory_unavailable")
    assert "internal-host" not in response.get_json()["message"]


def test_lookup_and_super_admin_access_work(client, headers):
    assert client.get(TENANT, headers=headers).status_code == 200
    for path in ("onboarding", "tasks", "process-models"):
        assert client.get(f"/v1.0/{path}?tenantId=t1", headers=headers).status_code == 200, path
