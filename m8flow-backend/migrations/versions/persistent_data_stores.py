# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

"""Add persistent tenant-scoped BPMN Data Store documents.

Downgrade removes this feature's stored documents; back them up first.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "persistent_data_stores"
down_revision = "merge_message_runtime_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The historical bootstrap builds current model metadata on a fresh DB.
    if not sa.inspect(op.get_bind()).has_table("m8flow_data_store"):
        op.create_table(
            "m8flow_data_store",
            sa.Column("m8f_tenant_id", sa.String(255), sa.ForeignKey("m8flow_tenant.id"), primary_key=True),
            sa.Column("store_key", sa.String(255), primary_key=True),
            sa.Column("document", sa.JSON(none_as_null=False), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("version > 0", name="ck_m8flow_data_store_version"),
        )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE m8flow_data_store ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE m8flow_data_store FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS m8flow_data_store_tenant_isolation ON m8flow_data_store")
        op.execute(
            "CREATE POLICY m8flow_data_store_tenant_isolation ON m8flow_data_store "
            "USING (m8f_tenant_id = current_setting('app.current_tenant', true)) "
            "WITH CHECK (m8f_tenant_id = current_setting('app.current_tenant', true))"
        )
        op.execute("DROP POLICY IF EXISTS m8flow_data_store_super_admin_select ON m8flow_data_store")
        op.execute(
            "CREATE POLICY m8flow_data_store_super_admin_select ON m8flow_data_store FOR SELECT "
            "USING (current_setting('app.bypass_rls', true) = 'on')"
        )


def downgrade() -> None:
    op.drop_table("m8flow_data_store")
