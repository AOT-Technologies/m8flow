# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The tenant DMN library. Reading and managing it are separate grants in m8flow.yml."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from flask import g, request
from sqlalchemy.orm import Session

from m8flow_backend.auth import (
    require_catalog_write_tenant_id,
    require_current_user,
    require_tenant_id,
    resolve_read_tenant_id,
)
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.catalog import dmn_library
from m8flow_backend.errors import ApiError
from m8flow_backend.helpers.response_helper import handle_api_errors, success_response

_can_read = require_permission(forbidden_message="Not permitted to view the DMN library")
_can_manage = require_permission(forbidden_message="Not permitted to change the DMN library")


def _required_revision() -> str:
    token = (request.headers.get("If-Match") or "").strip().strip('"')
    if not token:
        raise ApiError("working_revision_required", "A working revision is required. Reload the DMN.", 428)
    return token


@contextmanager
def _transaction() -> Iterator[Session]:
    session = g.db_session
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise


@handle_api_errors
@_can_read
def list_dmns():
    tenant_id = resolve_read_tenant_id(require_current_user())
    return success_response(dmn_library.summaries(g.db_session, tenant_id), 200)


@handle_api_errors
@_can_manage
def create_dmn(body: dict[str, Any]):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    with _transaction() as session:
        entry = dmn_library.create(
            session, tenant_id, body["key"], display_name=body.get("display_name") or "",
            description=body.get("description") or "", dmn_xml=body.get("dmn_xml"),
        )
        result = dmn_library.detail(session, entry)
    return success_response(result, 201)


@handle_api_errors
@_can_read
def get_dmn(key: str):
    session = g.db_session
    tenant_id = require_tenant_id(require_current_user())
    result = dmn_library.detail(session, dmn_library.get(session, tenant_id, key))
    # Only here: it reads every process model, too slow for writes, which hold the tenant's catalog lock.
    result["used_by"] = dmn_library.usage(session, tenant_id, key)
    return success_response(result, 200)


@handle_api_errors
@_can_read
def get_dmn_version(key: str, version: int):
    session = g.db_session
    tenant_id = require_tenant_id(require_current_user())
    entry = dmn_library.get(session, tenant_id, key)
    return success_response(dmn_library.version_detail(dmn_library.get_version(session, entry, version)), 200)


@handle_api_errors
@_can_manage
def update_dmn(key: str, body: dict[str, Any]):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    with _transaction() as session:
        entry = dmn_library.for_write(session, tenant_id, key, expected=_required_revision())
        dmn_library.update(
            entry, display_name=body.get("display_name"), description=body.get("description"),
            dmn_xml=body.get("dmn_xml"),
        )
        result = dmn_library.detail(session, entry)
    return success_response(result, 200)


@handle_api_errors
@_can_manage
def publish_dmn(key: str):
    user = require_current_user()
    tenant_id = require_catalog_write_tenant_id(user)
    with _transaction() as session:
        entry = dmn_library.for_write(session, tenant_id, key, expected=_required_revision())
        dmn_library.publish(session, entry, username=user.username)
        result = dmn_library.detail(session, entry)
    return success_response(result, 200)


@handle_api_errors
@_can_manage
def restore_dmn(key: str, body: dict[str, Any]):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    with _transaction() as session:
        entry = dmn_library.for_write(session, tenant_id, key, expected=_required_revision())
        dmn_library.restore(session, entry, body["version"])
        result = dmn_library.detail(session, entry)
    return success_response(result, 200)


@handle_api_errors
@_can_manage
def delete_dmn(key: str):
    tenant_id = require_catalog_write_tenant_id(require_current_user())
    with _transaction() as session:
        dmn_library.delete(session, dmn_library.for_write(session, tenant_id, key, expected=None))
    return success_response({"ok": True}, 200)
