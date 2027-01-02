# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Add the tenant DMN library: shared DMN files and their published versions.

Databases created by the root revision already have these tables, because it
builds from the live ORM metadata, so the create is skipped there. The row-level
security policies are applied either way.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "dmn_library"
down_revision = "process_instance_cancellation"
branch_labels = None
depends_on = None

ENTRY = "m8flow_dmn_library"
VERSION = "m8flow_dmn_library_version"

_TENANT_PREDICATE = "(m8f_tenant_id = current_setting('app.current_tenant', true))"
_BYPASS_PREDICATE = "(current_setting('app.bypass_rls', true) = 'on')"


def _enable_rls(table: str) -> None:
    """Tenant isolation plus SELECT-only super-admin bypass. PostgreSQL only."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.DDL(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    # Also when the app connects as the role that owns the tables.
    op.execute(sa.DDL(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
    op.execute(
        sa.DDL(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING {_TENANT_PREDICATE} WITH CHECK {_TENANT_PREDICATE}"
        )
    )
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {table}_super_admin_select ON {table}"))
    op.execute(
        sa.DDL(f"CREATE POLICY {table}_super_admin_select ON {table} FOR SELECT USING {_BYPASS_PREDICATE}")
    )


def upgrade() -> None:
    op.create_table(
        ENTRY,
        sa.Column("m8f_tenant_id", sa.String(255), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("working_xml", sa.Text(), nullable=False),
        sa.Column("working_revision", sa.String(32), nullable=False),
        sa.Column("latest_version", sa.Integer()),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        VERSION,
        sa.Column("m8f_tenant_id", sa.String(255), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("dmn_xml", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_by", sa.String(255), nullable=False),
        if_not_exists=True,
    )
    for table in (ENTRY, VERSION):
        _enable_rls(table)


def downgrade() -> None:
    # Dropping a table drops its policies.
    op.drop_table(VERSION)
    op.drop_table(ENTRY)
