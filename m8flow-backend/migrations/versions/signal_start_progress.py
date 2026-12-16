# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Mirror core's Parallel Multiple Signal Start persistence and register deployed starts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

revision = "host_signal_start_progress"
down_revision = "core_conditional_start_schema"
branch_labels = None
depends_on = None

_TABLE = "signal_start_progress"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite" and not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN")
    if not sa.inspect(bind).has_table(_TABLE):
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
                ["m8f_tenant_id", "publication_id"],
                ["signal_publication.m8f_tenant_id", "signal_publication.id"],
            ),
        )
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE signal_start_progress ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE signal_start_progress FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_scope ON signal_start_progress")
        op.execute(
            "CREATE POLICY tenant_scope ON signal_start_progress "
            "USING (m8f_tenant_id = current_setting('app.current_tenant', true)) "
            "WITH CHECK (m8f_tenant_id = current_setting('app.current_tenant', true))"
        )
    _register_deployed_starts(bind)


def _register_deployed_starts(bind: sa.Connection) -> None:
    from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id
    from m8flow_backend.workflow import backfill_signal_starts

    tenant_ids = bind.execute(sa.text("SELECT id FROM m8flow_tenant ORDER BY id")).scalars().all()
    for tenant_id in tenant_ids:
        token = set_context_tenant_id(tenant_id)
        try:
            with Session(bind=bind, join_transaction_mode="create_savepoint") as session:
                backfill_signal_starts(session, tenant_id=tenant_id)
                session.commit()
        finally:
            reset_context_tenant_id(token)


def downgrade() -> None:
    bind = op.get_bind()
    tenant_ids = bind.execute(sa.text("SELECT id FROM m8flow_tenant ORDER BY id")).scalars().all()
    for tenant_id in tenant_ids:
        if bind.dialect.name == "postgresql":
            bind.execute(sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)"), {"tenant_id": tenant_id})
        bind.execute(sa.text(
            "UPDATE signal_registry_state SET version = 1 WHERE m8f_tenant_id = :tenant_id AND version = 2"
        ), {"tenant_id": tenant_id})
        bind.execute(sa.text(
            "UPDATE signal_delivery SET status = 'skipped', "
            "last_error = 'Multiple Signal Starts are unavailable after schema downgrade', "
            "delivered_at = CURRENT_TIMESTAMP WHERE m8f_tenant_id = :tenant_id AND status = 'pending' "
            "AND subscription_id IN (SELECT id FROM signal_subscription WHERE m8f_tenant_id = :tenant_id "
            "AND (subscription_key LIKE 'parallel-start:%' OR subscription_key LIKE 'multiple-start:%'))"
        ), {"tenant_id": tenant_id})
        bind.execute(sa.text(
            "UPDATE signal_subscription SET active = false WHERE m8f_tenant_id = :tenant_id "
            "AND (subscription_key LIKE 'parallel-start:%' OR subscription_key LIKE 'multiple-start:%')"
        ), {"tenant_id": tenant_id})
    op.drop_table(_TABLE)
