# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Tenant registrations that overlap in time. SQLite cannot show these races."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from m8flow_backend.errors import ApiError
from m8flow_backend.identity import ensure_tenant, tenant_registration
from m8flow_backend.integrations.auth.base.errors import TenantNotFound
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel
from tests.integration.support import tenant_session

pytestmark = pytest.mark.usefixtures("host_db")


@pytest.fixture(autouse=True)
def _outside_services(monkeypatch):
    def get_tenant(_ref):
        raise TenantNotFound("missing")

    monkeypatch.setattr(
        tenant_registration,
        "get_auth_provider",
        lambda: SimpleNamespace(directory_admin=SimpleNamespace(get_tenant=get_tenant)),
    )
    # The Vault call sits between the insert and the commit: keep that window open.
    monkeypatch.setattr(
        tenant_registration, "provision_vault_identity_if_enabled", lambda _id: time.sleep(0.3)
    )


def _request(label: str) -> dict[str, str]:
    suffix = uuid.uuid4().hex[:8]
    return {"tenant_id": str(uuid.uuid4()), "slug": f"{label}-{suffix}", "name": f"{label} {suffix}"}


def _register(request: dict[str, str], barrier: Barrier | None = None):
    with tenant_session(None) as session:
        if barrier:
            barrier.wait(timeout=10)
        try:
            return tenant_registration.register_tenant(session, **request, registered_by="root").created
        except ApiError as error:
            return error.status_code


def _register_together(*requests: dict[str, str]) -> list:
    barrier = Barrier(len(requests))
    with ThreadPoolExecutor(len(requests)) as executor:
        futures = [executor.submit(_register, request, barrier) for request in requests]
        return sorted(future.result(timeout=30) for future in futures)


def _rows(admin_engine, **where) -> list:
    with admin_engine.connect() as connection:
        query = sa.select(M8flowTenantModel.slug, M8flowTenantModel.name).filter_by(**where)
        return [tuple(row) for row in connection.execute(query)]


def test_simultaneous_identical_requests_create_one_tenant(admin_engine):
    request = _request("same")

    assert _register_together(request, request) == [False, True]
    assert len(_rows(admin_engine, slug=request["slug"])) == 1


def test_simultaneous_requests_cannot_share_a_name(admin_engine):
    first = _request("name")
    second = {**_request("name"), "name": first["name"]}

    assert _register_together(first, second) == [True, 409]
    assert len(_rows(admin_engine, name=first["name"])) == 1


def test_login_placeholder_race_is_recovered(admin_engine):
    request = _request("login")
    with ThreadPoolExecutor(1) as executor:
        with tenant_session(None) as login:
            ensure_tenant(login, tenant_id=request["tenant_id"])
            registration = executor.submit(_register, request)
            _wait_until_blocked(admin_engine)
        assert registration.result(timeout=30) is False

    assert _rows(admin_engine, id=request["tenant_id"]) == [(request["slug"], request["name"])]


def _wait_until_blocked(admin_engine) -> None:
    """Wait for the registration's insert to block on the login's uncommitted row."""
    blocked = sa.text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock' AND query LIKE 'INSERT INTO m8flow_tenant%'"
    )
    for _ in range(100):
        with admin_engine.connect() as connection:
            if connection.scalar(blocked):
                return
        time.sleep(0.05)
    pytest.fail("The registration never waited for the login's row.")
