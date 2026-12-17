# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Add the signal start progress and conditional start tables used by core."""

import sqlalchemy as sa
from alembic import op

revision = "core_start_state"
down_revision = "merge_message_runtime_schema"
branch_labels = None
depends_on = None

TABLES = (
    "signal_start_progress",
    "conditional_start",
    "conditional_start_state",
    "process_model_fact",
    "process_model_fact_log",
    "process_model_fact_source",
)


def upgrade() -> None:
    from m8flow_core.models import Base

    bind = op.get_bind()
    # Fresh installations may already have the pinned core tables via the root migration.
    Base.metadata.create_all(bind, tables=[Base.metadata.tables[name] for name in TABLES])
    if bind.dialect.name != "postgresql":
        return

    quote = bind.dialect.identifier_preparer.quote
    tenant = "m8f_tenant_id = current_setting('app.current_tenant', true)"
    bypass = "current_setting('app.bypass_rls', true) = 'on'"
    for name in TABLES:
        table = quote(name)
        policy = quote(f"{name}_tenant_isolation")
        read_policy = quote(f"{name}_super_admin_select")
        op.execute(sa.DDL(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.DDL(f"DROP POLICY IF EXISTS {policy} ON {table}"))
        op.execute(sa.DDL(f"CREATE POLICY {policy} ON {table} FOR ALL USING ({tenant}) WITH CHECK ({tenant})"))
        op.execute(sa.DDL(f"DROP POLICY IF EXISTS {read_policy} ON {table}"))
        op.execute(sa.DDL(f"CREATE POLICY {read_policy} ON {table} FOR SELECT USING ({bypass})"))


def downgrade() -> None:
    # Retain facts and pending start state across a host rollback.
    pass
