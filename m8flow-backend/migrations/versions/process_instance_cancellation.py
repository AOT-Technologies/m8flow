# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Add m8flow_process_instance_cancellation (who cancelled an instance, and why).

Core records ``process_instance_cancel_requested`` with the acting user but has
no column for a reason, so the host keeps it. Databases created by the root
revision already have this table -- it builds from the live ORM metadata -- so
the create is skipped there (same guard as b7e1c2d3f4a5). The PostgreSQL
row-level-security policy pair the root revision puts on every tenant-scoped
table is (re)applied either way, idempotently.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "process_instance_cancellation"
down_revision = "task_search_variables"
branch_labels = None
depends_on = None

TABLE_NAME = "m8flow_process_instance_cancellation"

# Same names and predicates as the root revision's _enable_rls (1518b05122bc).
_TENANT_PREDICATE = "(m8f_tenant_id = current_setting('app.current_tenant', true))"
_BYPASS_PREDICATE = "(current_setting('app.bypass_rls', true) = 'on')"


def _table_exists() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE_NAME)


def _enable_rls() -> None:
    """Tenant isolation + SELECT-only super-admin bypass. PostgreSQL only."""
    if op.get_bind().dialect.name != "postgresql":
        return
    tenant_policy = f"{TABLE_NAME}_tenant_isolation"
    bypass_policy = f"{TABLE_NAME}_super_admin_select"
    # sa.DDL like 1518b05122bc/b7e1c2d3f4a5; names are code constants. SQL pinned by test_rls_migration_sql.py.
    op.execute(sa.DDL(f"ALTER TABLE {TABLE_NAME} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {tenant_policy} ON {TABLE_NAME}"))
    op.execute(
        sa.DDL(
            f"CREATE POLICY {tenant_policy} ON {TABLE_NAME} "
            f"FOR ALL USING {_TENANT_PREDICATE} WITH CHECK {_TENANT_PREDICATE}"
        )
    )
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {bypass_policy} ON {TABLE_NAME}"))
    op.execute(
        sa.DDL(
            f"CREATE POLICY {bypass_policy} ON {TABLE_NAME} FOR SELECT USING {_BYPASS_PREDICATE}"
        )
    )


def _create_table() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("m8f_tenant_id", sa.String(255), nullable=False),
        sa.Column("process_instance_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Same name as the model's __table_args__ (the naming convention is too long here).
    op.create_index(
        "ix_m8flow_pi_cancellation_tenant_instance", TABLE_NAME, ["m8f_tenant_id", "process_instance_id"]
    )


def upgrade() -> None:
    if not _table_exists():
        _create_table()
    _enable_rls()


def downgrade() -> None:
    if not _table_exists():
        return
    op.drop_table(TABLE_NAME)
