# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""KV v2 path helpers for tenant-scoped secrets."""

from __future__ import annotations

import re
import uuid
from urllib.parse import quote

from m8flow_backend.config import vault_secret_path_prefix

_SECRET_KEY_PATTERN = re.compile(r"^\w+$")


def join_vault_path(*parts: str) -> str:
    return "/".join(part.strip().strip("/") for part in parts if part and part.strip().strip("/"))


def encode_tenant_component(tenant_id: str) -> str:
    normalized = (tenant_id or "").strip()
    if not normalized:
        raise ValueError("tenant_id must not be empty.")
    return quote(normalized, safe="._-")


def secret_root(tenant_id: str, *, prefix: str | None = None) -> str:
    return join_vault_path(
        prefix or vault_secret_path_prefix(),
        "tenants",
        encode_tenant_component(tenant_id),
        "secrets",
    )


def secret_path(tenant_id: str, key: str, *, prefix: str | None = None) -> str:
    cleaned = (key or "").strip()
    if not cleaned:
        raise ValueError("secret key must not be empty.")
    if ".." in cleaned or "/" in cleaned or not _SECRET_KEY_PATTERN.fullmatch(cleaned):
        raise ValueError("secret key must be a word (letters, digits, underscore).")
    return join_vault_path(secret_root(tenant_id, prefix=prefix), cleaned)


def configuration_variable_path(
    tenant_id: str, variable_id: str, *, prefix: str | None = None
) -> str:
    """Stable KV v2 path for a sensitive named configuration variable."""
    cleaned = (variable_id or "").strip()
    try:
        normalized_id = str(uuid.UUID(cleaned))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("configuration variable ID must be a UUID.") from exc
    return join_vault_path(
        secret_root(tenant_id, prefix=prefix),
        "configuration-variable",
        normalized_id,
    )


def connector_configuration_path(
    tenant_id: str, configuration_id: int | str, *, prefix: str | None = None
) -> str:
    """Stable KV v2 path for a connector profile's sensitive fields.

    UUID keys are used for new profiles. Positive integer keys remain accepted
    so profiles written by the earlier provider-document implementation stay
    readable until they are migrated.
    """
    normalized_id = str(configuration_id).strip()
    try:
        normalized_id = str(uuid.UUID(normalized_id))
    except (ValueError, AttributeError, TypeError):
        if not normalized_id.isdecimal() or int(normalized_id) < 1:
            raise ValueError("connector configuration key must be a UUID or positive integer.")
    return join_vault_path(
        secret_root(tenant_id, prefix=prefix),
        "connector-configuration",
        normalized_id,
    )
