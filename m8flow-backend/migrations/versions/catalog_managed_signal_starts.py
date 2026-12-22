# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Bring existing catalog releases under host Signal Start lifecycle control."""

import logging
from hashlib import sha256

import sqlalchemy as sa
from alembic import op

revision = "catalog_managed_signal_starts"
down_revision = "core_task_retry_attempt"
branch_labels = None
depends_on = None

_MANAGED_SIGNAL_STARTS = "__m8f_managed_signal_starts"
_MODEL_IDENTIFIER = "__m8f_process_model_identifier"
_SET_TENANT = sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)")
_LOGGER = logging.getLogger(__name__)


def _active_definition_ids(model, release, definitions):
    if model.deleted or model.status != "published":
        return set()

    if release is not None:
        reference = f"{release.generation}:{release.version}"
        names = [name for name in release.contents["files"] if name.lower().endswith(".bpmn")]
        digests = {
            sha256(f"m8flow:release:{reference}:{name}".encode()).hexdigest() for name in names
        }
        ids = {row.id for row in definitions if row.process_xml_digest in digests}
        if len(ids) != len(names):
            ids.update(row.id for row in definitions if (
                row.bpmn_version_control_type == "m8flow_release"
                and row.bpmn_version_control_identifier == reference
            ))
        if names and len(ids) == len(names):
            return ids

        if release.published_at is not None:
            _LOGGER.warning(
                "Preserving existing Signal Starts: cannot resolve definitions for published release %s of %s in tenant %s",
                reference, model.model_id, model.m8f_tenant_id,
            )
            return None

    # Imported legacy releases may predate release-specific definition metadata.
    # Preserve their existing active set until the catalog next deploys them.
    _LOGGER.warning("Preserving legacy Signal Starts for %s in tenant %s", model.model_id, model.m8f_tenant_id)
    return None


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData()
    definitions = sa.Table("bpmn_process_definition", metadata, autoload_with=bind, resolve_fks=False)
    models = sa.Table("m8flow_process_model_state", metadata, autoload_with=bind, resolve_fks=False)
    releases = sa.Table("m8flow_process_model_release", metadata, autoload_with=bind, resolve_fks=False)
    subscriptions = sa.Table("signal_subscription", metadata, autoload_with=bind, resolve_fks=False)
    tenants = sa.table("m8flow_tenant", sa.column("id"))
    postgres = bind.dialect.name == "postgresql"
    previous_tenant = bind.scalar(sa.text("SELECT current_setting('app.current_tenant', true)")) if postgres else None
    model_identifier = sa.func.coalesce(
        sa.func.nullif(definitions.c.properties_json[_MODEL_IDENTIFIER].as_string(), ""),
        definitions.c.bpmn_identifier,
    )
    matching_model = sa.exists().where(
        models.c.m8f_tenant_id == definitions.c.m8f_tenant_id,
        models.c.model_id == model_identifier,
    )
    select_definitions = sa.select(definitions.c.id, definitions.c.properties_json).where(
        definitions.c.m8f_tenant_id == sa.bindparam("tenant_id"),
        matching_model,
        definitions.c.properties_json[_MANAGED_SIGNAL_STARTS].as_boolean().is_distinct_from(sa.true()),
    )
    update_definition = definitions.update().where(
        definitions.c.m8f_tenant_id == sa.bindparam("tenant_id"),
        definitions.c.id == sa.bindparam("definition_id"),
    )
    for tenant_id in bind.scalars(sa.select(tenants.c.id)).all():
        params = {"tenant_id": tenant_id}
        if postgres:
            bind.execute(_SET_TENANT, params)

        for model in bind.execute(sa.select(models).where(models.c.m8f_tenant_id == tenant_id)):
            starts = subscriptions.c.m8f_tenant_id == tenant_id, subscriptions.c.kind == "start",
            model_starts = subscriptions.update().where(
                *starts, subscriptions.c.process_model_identifier == model.model_id,
            )
            if not bind.scalar(sa.select(sa.exists().where(
                *starts, subscriptions.c.process_model_identifier == model.model_id,
            ))):
                continue
            model_definitions = bind.execute(sa.select(definitions).where(
                definitions.c.m8f_tenant_id == tenant_id, model_identifier == model.model_id,
            )).all()
            release = bind.execute(sa.select(releases).where(
                releases.c.m8f_tenant_id == tenant_id,
                releases.c.model_id == model.model_id,
                releases.c.generation == model.generation,
                releases.c.version == model.latest_version,
            )).one_or_none()
            active_ids = _active_definition_ids(model, release, model_definitions)
            if active_ids is not None:
                bind.execute(model_starts.values(active=False))
                if active_ids:
                    bind.execute(model_starts.where(subscriptions.c.definition_id.in_(active_ids)).values(active=True))

        updates = [
            {
                **params,
                "definition_id": definition_id,
                "properties_json": {**(properties or {}), _MANAGED_SIGNAL_STARTS: True},
            }
            for definition_id, properties in bind.execute(select_definitions, params)
        ]
        if updates:
            bind.execute(update_definition, updates)
    if postgres:
        bind.execute(_SET_TENANT, {"tenant_id": previous_tenant or ""})


def downgrade() -> None:
    # Retain the ownership marker so a beta 9 registry refresh still respects the catalog.
    pass
