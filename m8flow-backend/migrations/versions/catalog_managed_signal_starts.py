# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Keep existing catalog releases under host Signal Start lifecycle control."""

import sqlalchemy as sa
from alembic import op

revision = "catalog_managed_signal_starts"
down_revision = "core_start_state"
branch_labels = None
depends_on = None

_MANAGED_SIGNAL_STARTS = "__m8f_managed_signal_starts"
_MODEL_IDENTIFIER = "__m8f_process_model_identifier"
_SET_TENANT = sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)")


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData()
    definitions = sa.Table("bpmn_process_definition", metadata, autoload_with=bind, resolve_fks=False)
    models = sa.Table("m8flow_process_model_state", metadata, autoload_with=bind, resolve_fks=False)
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
