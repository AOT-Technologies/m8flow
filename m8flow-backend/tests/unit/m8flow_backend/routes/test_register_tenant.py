# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from types import SimpleNamespace

import pytest

from m8flow_backend.identity import tenant_registration
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, TenantNotFound
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel
from m8flow_backend.services.tenant_service import INVALID_TENANT_NAME_MESSAGE
from tests.unit.m8flow_backend.routes.test_tenant_registry_reads import _headers, _provision

ORG = "3f0d9a52-6c1b-4e8f-9a77-5b2c1d0e4fab"
BODY = {"id": ORG, "slug": "abc-bank", "name": "ABC Bank"}
URL = "/v1.0/m8flow/tenants"


@pytest.fixture(autouse=True)
def keycloak(monkeypatch):
    state = SimpleNamespace(error=TenantNotFound("missing"))

    def get_tenant(_ref):
        raise state.error

    monkeypatch.setattr(
        tenant_registration,
        "get_auth_provider",
        lambda: SimpleNamespace(directory_admin=SimpleNamespace(get_tenant=get_tenant)),
    )
    return state


def _super_admin(client, db_session):
    return _headers(client, _provision(db_session, username="root", groups=["super-admin"]))


@pytest.mark.parametrize("version", ["v1.0", "v2.0"])
def test_super_admin_registers_tenant(client, db_session, version):
    headers = _super_admin(client, db_session)
    url = f"/{version}/m8flow/tenants"

    first = client.post(url, json=BODY, headers=headers)
    repeat = client.post(url, json=BODY, headers=headers)

    assert first.status_code == 201
    assert repeat.status_code == 200
    body = first.get_json()
    assert {key: body[key] for key in BODY} == BODY
    assert (body["status"], body["organizationFound"], body["createdBy"]) == ("ACTIVE", False, "root")
    assert repeat.get_json() == body
    assert client.get(f"{url}/{ORG}", headers=headers).get_json()["slug"] == "abc-bank"


@pytest.mark.parametrize("role", ["editor", "reviewer", "tenant-admin"])
def test_other_roles_cannot_register(client, db_session, role):
    headers = _headers(client, _provision(db_session, username=role, groups=[f"t1:{role}"]))

    response = client.post(URL, json=BODY, headers=headers)

    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"
    assert db_session.get(M8flowTenantModel, ORG) is None


def test_unauthenticated_is_401(client):
    assert client.post(URL, json=BODY).status_code == 401


@pytest.mark.parametrize("field", ["id", "slug", "name"])
def test_missing_field_is_400(client, db_session, field):
    body = {key: value for key, value in BODY.items() if key != field}

    response = client.post(URL, json=body, headers=_super_admin(client, db_session))

    assert response.status_code == 400
    assert field in response.get_json()["message"]


def test_invalid_name_is_400_with_message(client, db_session):
    response = client.post(URL, json={**BODY, "name": "a/b"}, headers=_super_admin(client, db_session))

    assert response.status_code == 400
    assert response.get_json()["message"] == INVALID_TENANT_NAME_MESSAGE


def test_keycloak_failure_is_503_without_details(client, db_session, keycloak):
    keycloak.error = ProviderUnavailable("internal-host refused")

    response = client.post(URL, json=BODY, headers=_super_admin(client, db_session))

    assert response.status_code == 503
    assert response.get_json()["error_code"] == "keycloak_unavailable"
    assert "internal-host" not in response.get_json()["message"]
    assert db_session.get(M8flowTenantModel, ORG) is None
