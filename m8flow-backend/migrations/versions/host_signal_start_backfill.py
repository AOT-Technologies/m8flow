# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Register published Signal Starts after the core schema is installed."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

revision = "host_signal_start_backfill"
down_revision = "core_signal_start_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id
    from m8flow_backend.workflow import backfill_signal_starts

    bind = op.get_bind()
    if bind.dialect.name == "sqlite" and not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN")

    postgres = bind.dialect.name == "postgresql"
    previous_tenant = bind.scalar(sa.text("SELECT current_setting('app.current_tenant', true)")) if postgres else None
    set_tenant = sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)")
    tenant_ids = bind.execute(sa.text("SELECT id FROM m8flow_tenant ORDER BY id")).scalars().all()
    for tenant_id in tenant_ids:
        token = set_context_tenant_id(tenant_id)
        try:
            with Session(bind=bind, join_transaction_mode="create_savepoint") as session:
                if postgres:
                    session.execute(set_tenant, {"tenant_id": tenant_id})
                backfill_signal_starts(session, tenant_id=tenant_id)
                session.commit()
        finally:
            reset_context_tenant_id(token)
    if postgres:
        bind.execute(set_tenant, {"tenant_id": previous_tenant or ""})


def downgrade() -> None:
    # The previous host revision already supports these subscriptions and progress.
    # Keep the registry intact; its owning schema migration handles older releases.
    pass
