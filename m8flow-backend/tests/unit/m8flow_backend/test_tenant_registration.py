# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from m8flow_backend.errors import ApiError
from m8flow_backend.identity import ensure_tenant, tenant_registration
from m8flow_backend.integrations.auth.base.errors import ProviderUnavailable, TenantNotFound
from m8flow_backend.integrations.auth.base.models import Tenant, TenantRef
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus
from m8flow_backend.secrets.provisioning import TenantVaultProvisioningError
from m8flow_backend.services.tenant_service import TenantService

ORG = "3f0d9a52-6c1b-4e8f-9a77-5b2c1d0e4fab"
OTHER = "b7a1c2d3-1111-4222-8333-944445555666"


class _Directory:
    """Finds by ID, then alias, like the Keycloak provider. Cannot change organizations."""

    def __init__(self):
        self.organizations: list[TenantRef] = []
        self.lookups = 0
        self.prepared: list[str | None] = []
        self.fail_lookup = self.fail_groups = False

    def get_tenant(self, ref):
        self.lookups += 1
        if self.fail_lookup:
            raise ProviderUnavailable("keycloak down")
        for field in ("id", "alias"):
            for organization in self.organizations:
                if getattr(ref, field) and getattr(organization, field) == getattr(ref, field):
                    return Tenant(ref=organization)
        raise TenantNotFound("missing")

    def ensure_default_groups(self, ref):
        if self.fail_groups:
            raise ProviderUnavailable("keycloak down")
        self.prepared.append(ref.id)
        return []


@pytest.fixture
def directory(monkeypatch):
    fake = _Directory()
    monkeypatch.setattr(
        tenant_registration, "get_auth_provider", lambda: SimpleNamespace(directory_admin=fake)
    )
    return fake


@pytest.fixture
def vault(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(tenant_registration, "provision_vault_identity_if_enabled", calls.append)
    return calls


def _register(session, *, tenant_id=ORG, slug="abc-bank", name="ABC Bank"):
    return tenant_registration.register_tenant(
        session, tenant_id=tenant_id, slug=slug, name=name, registered_by="root"
    )


def _rows(session):
    return sorted(
        (t.id, t.slug, t.name, t.status)
        for t in session.scalars(select(M8flowTenantModel).execution_options(populate_existing=True))
    )


def _add(session, tenant_id, *, slug=None, name=None, status=TenantStatus.ACTIVE):
    ensure_tenant(session, tenant_id=tenant_id, slug=slug, name=name).status = status
    session.commit()


def test_registers_before_organization_exists(db_session, directory, vault):
    result = _register(db_session)
    db_session.rollback()  # the registration must already be committed

    assert (result.created, result.organization_found) == (True, False)
    assert _rows(db_session) == [(ORG, "abc-bank", "ABC Bank", TenantStatus.ACTIVE)]
    assert result.tenant.created_by == "root"
    assert directory.prepared == []
    assert vault == [ORG]


def test_repeat_call_finishes_groups_once_organization_exists(db_session, directory, vault):
    _register(db_session)
    directory.organizations = [TenantRef(id=ORG, alias="abc-bank")]

    result = _register(db_session)

    assert (result.created, result.organization_found) == (False, True)
    assert directory.prepared == [ORG]
    assert len(_rows(db_session)) == 1


def test_repeat_call_keeps_renamed_tenant(db_session, directory, vault):
    _register(db_session).tenant.name = "Renamed"
    db_session.commit()

    assert _register(db_session).created is False
    assert _rows(db_session) == [(ORG, "abc-bank", "Renamed", TenantStatus.ACTIVE)]


def test_uppercase_id_is_the_same_tenant(db_session, directory, vault):
    _register(db_session, tenant_id=ORG.upper())

    assert _register(db_session).created is False
    assert [row[0] for row in _rows(db_session)] == [ORG]


@pytest.mark.parametrize(("stored_name", "expected_name"), [(None, "ABC Bank"), ("Renamed", "Renamed")])
def test_corrects_placeholder_from_early_login(db_session, directory, vault, stored_name, expected_name):
    _add(db_session, ORG, name=stored_name)

    result = _register(db_session)

    assert result.created is False
    assert _rows(db_session) == [(ORG, "abc-bank", expected_name, TenantStatus.ACTIVE)]
    assert vault == [ORG]


@pytest.mark.parametrize(
    ("existing", "organizations"),
    [
        pytest.param({"tenant_id": OTHER, "slug": "abc-bank", "name": "Other"}, [], id="slug-taken"),
        pytest.param({"tenant_id": OTHER, "slug": "other", "name": "abc bank"}, [], id="name-taken"),
        pytest.param({"tenant_id": "abc-bank"}, [], id="alias-used-as-id"),
        pytest.param({"tenant_id": "abc-bank", "slug": "other", "name": "Other"}, [], id="slug-is-other-id"),
        pytest.param({"tenant_id": OTHER, "slug": ORG, "name": "Other"}, [], id="id-is-other-slug"),
        pytest.param({"tenant_id": ORG, "slug": "other", "name": "ABC Bank"}, [], id="slug-changed"),
        pytest.param(
            {"tenant_id": ORG, "slug": "abc-bank", "name": "ABC Bank", "status": TenantStatus.INACTIVE},
            [],
            id="inactive",
        ),
        pytest.param(None, [TenantRef(id=ORG, alias="other")], id="organization-has-other-alias"),
        pytest.param(None, [TenantRef(id=OTHER, alias="abc-bank")], id="alias-of-other-organization"),
        pytest.param(
            None,
            [TenantRef(id=ORG, alias="other"), TenantRef(id=OTHER, alias="abc-bank")],
            id="two-organizations",
        ),
    ],
)
def test_conflicts(db_session, directory, vault, existing, organizations):
    if existing:
        _add(db_session, **existing)
    directory.organizations = organizations
    before = _rows(db_session)

    with pytest.raises(ApiError) as error:
        _register(db_session)

    assert error.value.status_code == 409
    assert _rows(db_session) == before
    assert (vault, directory.prepared) == ([], [])


@pytest.mark.parametrize(
    "field",
    [
        {"tenant_id": "not-a-uuid"},
        *({"slug": slug} for slug in (" ", "a b", "a/b", "a:b", "a\0b", "a" * 256)),
        *({"name": name} for name in (" ", "a/b", "a" * 51)),
    ],
)
def test_rejects_invalid_input(db_session, directory, vault, field):
    with pytest.raises(ApiError) as error:
        _register(db_session, **field)

    assert error.value.status_code == 400
    if "name" in field:
        assert error.value.message == TenantService.validate_name(field["name"].strip())
    assert directory.lookups == 0


@pytest.mark.parametrize("failure", ["lookup", "groups", "vault"])
def test_failure_saves_nothing_and_can_be_retried(db_session, directory, vault, monkeypatch, failure):
    directory.organizations = [TenantRef(id=ORG, alias="abc-bank")]
    with monkeypatch.context() as broken:
        if failure == "vault":

            def unavailable(_tenant_id):
                raise TenantVaultProvisioningError("vault down")

            broken.setattr(tenant_registration, "provision_vault_identity_if_enabled", unavailable)
        else:
            broken.setattr(directory, f"fail_{failure}", True)
        with pytest.raises(ApiError) as error:
            _register(db_session)

    assert error.value.status_code == 503
    assert "down" not in error.value.message
    db_session.commit()
    assert _rows(db_session) == []
    assert _register(db_session).created is True


def test_unexpected_error_leaves_nothing_in_the_session(db_session, directory, vault, monkeypatch):
    def broken(_tenant_id):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(tenant_registration, "provision_vault_identity_if_enabled", broken)

    with pytest.raises(RuntimeError):
        _register(db_session)

    db_session.commit()
    assert _rows(db_session) == []
