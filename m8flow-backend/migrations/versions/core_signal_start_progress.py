# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Install core signal-start progress and join the Data Store schema branch."""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "core_signal_start_progress"
down_revision = ("persistent_data_stores", "core_conditional_start_schema")
branch_labels = None
depends_on = None

_TABLE = "signal_start_progress"
_OWNERSHIP = sa.table("m8flow_message_schema_ownership", sa.column("table_name"), sa.column("creation_marker"))
_SET_TENANT = sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)")


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        marker = f"ck_message_schema_{uuid4().hex}"
        bind.execute(_OWNERSHIP.delete().where(_OWNERSHIP.c.table_name == _TABLE))
        op.create_table(
            _TABLE,
            sa.Column("m8f_tenant_id", sa.String(255), sa.ForeignKey("m8flow_tenant.id"), primary_key=True),
            sa.Column("subscription_id", sa.Integer(), primary_key=True),
            sa.Column("publication_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(
                ["m8f_tenant_id", "subscription_id"],
                ["signal_subscription.m8f_tenant_id", "signal_subscription.id"],
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["m8f_tenant_id", "publication_id"], ["signal_publication.m8f_tenant_id", "signal_publication.id"]
            ),
            sa.CheckConstraint("m8f_tenant_id IS NOT NULL", name=marker),
        )
        bind.execute(_OWNERSHIP.insert().values(table_name=_TABLE, creation_marker=marker))

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE signal_start_progress ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE signal_start_progress FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS signal_start_progress_tenant_isolation ON signal_start_progress")
        op.execute(
            "CREATE POLICY signal_start_progress_tenant_isolation ON signal_start_progress "
            "USING (m8f_tenant_id = current_setting('app.current_tenant', true)) "
            "WITH CHECK (m8f_tenant_id = current_setting('app.current_tenant', true))"
        )
        op.execute("DROP POLICY IF EXISTS signal_start_progress_super_admin_select ON signal_start_progress")
        op.execute(
            "CREATE POLICY signal_start_progress_super_admin_select ON signal_start_progress FOR SELECT "
            "USING (current_setting('app.bypass_rls', true) = 'on')"
        )


def downgrade() -> None:
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"
    previous_tenant = bind.scalar(sa.text("SELECT current_setting('app.current_tenant', true)")) if postgres else None
    tenant_ids = bind.scalars(sa.text("SELECT id FROM m8flow_tenant ORDER BY id")).all()
    for tenant_id in tenant_ids:
        if postgres:
            bind.execute(_SET_TENANT, {"tenant_id": tenant_id})
        _restore_previous_core_queue(bind, tenant_id)
    if postgres:
        bind.execute(_SET_TENANT, {"tenant_id": previous_tenant or ""})

    inspector = sa.inspect(bind)
    if not inspector.has_table(_OWNERSHIP.name) or not inspector.has_table(_TABLE):
        return
    marker = bind.scalar(sa.select(_OWNERSHIP.c.creation_marker).where(_OWNERSHIP.c.table_name == _TABLE))
    if marker and any(check["name"] == marker for check in inspector.get_check_constraints(_TABLE)):
        op.drop_table(_TABLE)
        bind.execute(_OWNERSHIP.delete().where(_OWNERSHIP.c.table_name == _TABLE))


def _restore_previous_core_queue(bind: Connection, tenant_id: str) -> None:
    """Retire signal deliveries and scheduler jobs the previous core cannot run."""
    params = {"tenant_id": tenant_id}
    bind.execute(sa.text(
        "UPDATE signal_registry_state SET version = 1 WHERE m8f_tenant_id = :tenant_id AND version = 2"
    ), params)
    bind.execute(sa.text(
        "UPDATE signal_delivery SET status = 'skipped', "
        "last_error = 'Multiple Signal Starts are unavailable after schema downgrade', "
        "delivered_at = CURRENT_TIMESTAMP "
        "WHERE m8f_tenant_id = :tenant_id AND status = 'pending' "
        "AND subscription_id IN (SELECT id FROM signal_subscription WHERE m8f_tenant_id = :tenant_id "
        "AND (subscription_key LIKE 'parallel-start:%' OR subscription_key LIKE 'multiple-start:%'))"
    ), params)
    bind.execute(sa.text(
        "UPDATE signal_subscription SET active = false WHERE m8f_tenant_id = :tenant_id "
        "AND (subscription_key LIKE 'parallel-start:%' OR subscription_key LIKE 'multiple-start:%')"
    ), params)
    bind.execute(sa.text(
        "DELETE FROM scheduler_job WHERE m8f_tenant_id = :tenant_id AND job_type IN "
        "('conditional_start_occurrence', 'conditional_start_hold', 'fact_source_poll')"
    ), params)
