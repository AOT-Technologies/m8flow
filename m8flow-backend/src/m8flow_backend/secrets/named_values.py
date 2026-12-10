# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Tenant-scoped named configuration variables."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from m8flow_backend.errors import ApiError
from m8flow_backend.db import session_scope
from m8flow_backend.models.named_value import NamedValueModel
from m8flow_backend.secrets import (
    delete_configuration_value,
    delete_secret,
    get_configuration_value,
    get_secret_value,
    set_configuration_value,
)

LOGGER = logging.getLogger(__name__)
_NAME = re.compile(r"^[A-Za-z0-9_-]{1,255}$")
_CLEANUP_KEY = "m8flow_named_value_secret_cleanup"
_STAGED_CLEANUP_KEY = "m8flow_named_value_staged_secret_cleanup"
_CONFIGURATION_PROVIDER_KEY_PREFIX = "configuration-variable:"


@event.listens_for(Session, "after_commit")
def _cleanup_after_commit(session: Session) -> None:
    # The new provider pointer is durable now; only retire its predecessor.
    session.info.pop(_STAGED_CLEANUP_KEY, None)
    pending = session.info.pop(_CLEANUP_KEY, [])
    if not pending:
        return
    for tenant_id, variable_id, provider_key in pending:
        try:
            with session_scope() as cleanup_session:
                if cleanup_session.bind and cleanup_session.bind.dialect.name == "postgresql":
                    cleanup_session.execute(
                        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
                        {"tenant_id": tenant_id},
                    )
                _delete_provider_value(
                    cleanup_session,
                    tenant_id=tenant_id,
                    variable_id=variable_id,
                    provider_key=provider_key,
                )
        except ApiError as exc:
            if exc.status_code != 404:
                _log_cleanup_failure(exc)
        except Exception as exc:
            _log_cleanup_failure(exc)


def _log_cleanup_failure(exc: Exception) -> None:
    # Avoid logging exception messages or chained tracebacks from a secret
    # provider; retain only the exception class for operational diagnosis.
    LOGGER.warning("Named-value cleanup failed (error_type=%s)", type(exc).__name__)


@event.listens_for(Session, "after_rollback")
def _discard_pending_cleanup(session: Session) -> None:
    session.info.pop(_CLEANUP_KEY, None)
    pending = session.info.pop(_STAGED_CLEANUP_KEY, [])
    _run_staged_cleanup(pending)


def list_named_values(session: Session, *, tenant_id: str) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(NamedValueModel)
        .where(NamedValueModel.m8f_tenant_id == tenant_id)
        .order_by(func.lower(NamedValueModel.name), NamedValueModel.id)
    ).all()
    return [_serialize(row) for row in rows]


def _row_by_name(session: Session, *, tenant_id: str, name: str) -> NamedValueModel | None:
    return session.scalars(
        select(NamedValueModel).where(
            NamedValueModel.m8f_tenant_id == tenant_id,
            func.lower(NamedValueModel.name) == name.lower(),
        )
    ).first()


def names_present(session: Session, *, tenant_id: str, names: tuple[str, ...]) -> set[str]:
    """Which of `names` the tenant has as configuration variables (names match case-insensitively;
    returns the spellings passed in). Presence only, no provider reads."""
    wanted = {name.lower(): name for name in names}
    found = session.scalars(
        select(NamedValueModel.name).where(
            NamedValueModel.m8f_tenant_id == tenant_id,
            func.lower(NamedValueModel.name).in_(wanted),
        )
    ).all()
    return {wanted[name.lower()] for name in found}


def value_by_name(session: Session, *, tenant_id: str, name: str) -> str | None:
    """The current value of the tenant's configuration variable `name`, or None when there is no
    such variable, it has no value, or its provider value is missing.

    The explicit, tenant-scoped resolution interface for backend consumers (for example the NATS
    notification worker). Sensitive values are read from the secret provider (Vault when enabled);
    a caller must never log or return them."""
    row = _row_by_name(session, tenant_id=tenant_id, name=name)
    if row is None or not row.is_configured:
        return None
    if not row.is_sensitive:
        return _as_text(row.value)
    if not row.provider_key:
        return None
    configuration_id = _configuration_id_for_provider_key(row.provider_key, named_value_id=row.id)
    if configuration_id is not None:
        return get_configuration_value(session, tenant_id=tenant_id, variable_id=configuration_id)
    # Rows backfilled from legacy secrets still point at the secret's key.
    return get_secret_value(session, tenant_id=tenant_id, key=row.provider_key)


def get_named_value(session: Session, *, tenant_id: str, variable_id: str) -> dict[str, Any]:
    return _serialize(_get_row(session, tenant_id=tenant_id, variable_id=variable_id))


def _as_text(value: Any) -> str | None:
    """An ordinary value (stored as JSON) as text: strings as typed, booleans as
    True/False (value_by_name's existing contract), whole numbers without a trailing .0
    (so a port saved as 465.0 reads as 465), anything else as JSON."""
    if value is None or isinstance(value, str | bool):
        return None if value is None else str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int | float):
        return str(value)
    return json.dumps(value, sort_keys=True)


def create_named_value(
    session: Session,
    *,
    tenant_id: str,
    body: dict[str, Any],
    user_id: int,
) -> dict[str, Any]:
    name = _validated_name(body.get("name"))
    description = _description(body.get("description"))
    sensitive = body.get("is_sensitive", False)
    if not isinstance(sensitive, bool):
        raise ApiError("validation_error", "is_sensitive must be a boolean.", 400)
    _ensure_name_available(session, tenant_id=tenant_id, name=name)
    if "value" not in body or body["value"] is None or body["value"] == "":
        raise ApiError("validation_error", "A non-empty value is required.", 400)

    variable_id = str(uuid.uuid4())
    row = NamedValueModel(
        id=variable_id,
        m8f_tenant_id=tenant_id,
        name=name,
        description=description,
        is_sensitive=sensitive,
        value=None if sensitive else body["value"],
        is_configured=True,
        provider_key=variable_id if sensitive else None,
        created_by_user_id=user_id,
    )
    if sensitive:
        _require_secret_string(body["value"])
        set_configuration_value(
            session,
            tenant_id=tenant_id,
            variable_id=variable_id,
            value=body["value"],
            user_id=user_id,
        )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        _cleanup_failed_create(session, row)
        raise _name_conflict(name) from exc
    return _serialize(row)


def update_named_value(
    session: Session,
    *,
    tenant_id: str,
    variable_id: str,
    body: dict[str, Any],
    user_id: int,
) -> dict[str, Any]:
    row = _get_row(session, tenant_id=tenant_id, variable_id=variable_id)
    if "name" in body:
        updated_name = _validated_name(body["name"])
        if updated_name.casefold() != row.name.casefold():
            _ensure_name_available(
                session,
                tenant_id=tenant_id,
                name=updated_name,
                except_id=row.id,
            )
        row.name = updated_name
    if "description" in body:
        row.description = _description(body["description"])

    target_sensitive = body.get("is_sensitive", row.is_sensitive)
    if not isinstance(target_sensitive, bool):
        raise ApiError("validation_error", "is_sensitive must be a boolean.", 400)
    has_value = "value" in body and body["value"] not in (None, "")

    if target_sensitive:
        if not row.is_sensitive:
            if not has_value:
                raise ApiError(
                    "validation_error",
                    "Supply a new value when changing a variable to sensitive.",
                    400,
                )
            _require_secret_string(body["value"])
            row.value = None
            row.provider_key = _stage_configuration_value(
                session,
                tenant_id=tenant_id,
                value=body["value"],
                user_id=user_id,
            )
            row.is_configured = True
        elif has_value:
            _require_secret_string(body["value"])
            old_key = row.provider_key
            row.provider_key = _stage_configuration_value(
                session,
                tenant_id=tenant_id,
                value=body["value"],
                user_id=user_id,
            )
            if old_key and old_key != row.provider_key:
                _schedule_cleanup(session, tenant_id, row.id, old_key)
            row.is_configured = True
        row.is_sensitive = True
    else:
        if row.is_sensitive:
            if not has_value:
                raise ApiError(
                    "validation_error",
                    "Supply a new value when changing a variable to non-sensitive.",
                    400,
                )
            old_key = row.provider_key
            row.value = body["value"]
            row.provider_key = None
            row.is_configured = True
            if old_key:
                _schedule_cleanup(session, tenant_id, row.id, old_key)
        elif has_value:
            row.value = body["value"]
            row.is_configured = True
        row.is_sensitive = False

    try:
        session.flush()
    except IntegrityError as exc:
        name = row.name
        session.rollback()
        raise _name_conflict(name) from exc
    return _serialize(row)


def delete_named_value(session: Session, *, tenant_id: str, variable_id: str) -> None:
    row = _get_row(session, tenant_id=tenant_id, variable_id=variable_id)
    if row.is_sensitive and row.provider_key:
        _schedule_cleanup(session, tenant_id, row.id, row.provider_key)
    session.delete(row)
    session.flush()


def _stage_configuration_value(
    session: Session,
    *,
    tenant_id: str,
    value: str,
    user_id: int,
) -> str:
    """Write a replacement at a fresh key and return its DB pointer.

    A distinct key prevents a database rollback from exposing the replacement
    through the still-committed pointer. The ``cv_`` marker distinguishes this
    configuration-variable path from legacy generic secret keys.
    """
    configuration_id = str(uuid.uuid4())
    set_configuration_value(
        session,
        tenant_id=tenant_id,
        variable_id=configuration_id,
        value=value,
        user_id=user_id,
    )
    provider_key = f"{_CONFIGURATION_PROVIDER_KEY_PREFIX}{configuration_id}"
    session.info.setdefault(_STAGED_CLEANUP_KEY, []).append((tenant_id, configuration_id))
    return provider_key


def _schedule_cleanup(session: Session, tenant_id: str, variable_id: str, provider_key: str) -> None:
    session.info.setdefault(_CLEANUP_KEY, []).append((tenant_id, variable_id, provider_key))


def _delete_provider_value(
    session: Session, *, tenant_id: str, variable_id: str, provider_key: str
) -> None:
    configuration_id = _configuration_id_for_provider_key(
        provider_key, named_value_id=variable_id
    )
    if configuration_id is not None:
        delete_configuration_value(
            session, tenant_id=tenant_id, variable_id=configuration_id
        )
    else:
        delete_secret(session, tenant_id=tenant_id, key=provider_key)


def _configuration_id_for_provider_key(
    provider_key: str, *, named_value_id: str
) -> str | None:
    if provider_key == named_value_id:
        return named_value_id
    if provider_key.startswith(_CONFIGURATION_PROVIDER_KEY_PREFIX):
        return provider_key[len(_CONFIGURATION_PROVIDER_KEY_PREFIX) :]
    return None


def _run_staged_cleanup(
    pending: list[tuple[str, str]],
) -> None:
    for tenant_id, configuration_id in pending:
        try:
            with session_scope() as cleanup_session:
                if cleanup_session.bind and cleanup_session.bind.dialect.name == "postgresql":
                    cleanup_session.execute(
                        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
                        {"tenant_id": tenant_id},
                    )
                delete_configuration_value(
                    cleanup_session,
                    tenant_id=tenant_id,
                    variable_id=configuration_id,
                )
        except ApiError as exc:
            if exc.status_code != 404:
                _log_cleanup_failure(exc)
        except Exception as exc:
            _log_cleanup_failure(exc)


def _cleanup_failed_create(session: Session, row: NamedValueModel) -> None:
    tenant_id = row.m8f_tenant_id
    variable_id = row.id
    sensitive = row.is_sensitive
    session.rollback()
    if sensitive:
        try:
            delete_configuration_value(
                session,
                tenant_id=tenant_id,
                variable_id=variable_id,
            )
        except Exception:
            LOGGER.warning("Could not clean up failed named-value write", exc_info=True)


def _get_row(session: Session, *, tenant_id: str, variable_id: str) -> NamedValueModel:
    try:
        parsed_id = str(uuid.UUID(variable_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError("not_found", "Configuration variable not found.", 404) from exc
    row = session.scalar(
        select(NamedValueModel).where(
            NamedValueModel.id == parsed_id,
            NamedValueModel.m8f_tenant_id == tenant_id,
        )
    )
    if row is None:
        raise ApiError("not_found", "Configuration variable not found.", 404)
    return row


def _ensure_name_available(
    session: Session,
    *,
    tenant_id: str,
    name: str,
    except_id: str | None = None,
) -> None:
    statement = select(NamedValueModel.id).where(
        NamedValueModel.m8f_tenant_id == tenant_id,
        func.lower(NamedValueModel.name) == name.casefold(),
    )
    if except_id is not None:
        statement = statement.where(NamedValueModel.id != except_id)
    if session.scalar(statement) is not None:
        raise _name_conflict(name)


def _serialize(row: NamedValueModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "tenantId": row.m8f_tenant_id,
        "name": row.name,
        "description": row.description,
        "isSensitive": row.is_sensitive,
        "isConfigured": row.is_configured,
        "value": None if row.is_sensitive else row.value,
        "createdAt": row.created_at.isoformat() if row.created_at else None,
        "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
    }


def _validated_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ApiError("validation_error", "name must be a string.", 400)
    name = value.strip()
    if not _NAME.fullmatch(name):
        raise ApiError(
            "validation_error",
            "Name must be 1-255 characters using letters, numbers, underscores, or hyphens.",
            400,
        )
    return name


def _description(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("validation_error", "description must be a string or null.", 400)
    return value.strip() or None


def _require_secret_string(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiError("validation_error", "Sensitive values must be non-empty strings.", 400)
    return value


def _name_conflict(name: str) -> ApiError:
    return ApiError(
        "configuration_variable_conflict",
        f"A configuration variable named '{name}' already exists in this tenant.",
        409,
    )
