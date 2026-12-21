# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

"""Install the core task retry attempt journal for host-managed databases."""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "core_task_retry_attempt"
down_revision = "task_assignment"
branch_labels = None
depends_on = None

_TABLE = "task_retry_attempt"
_OWNERSHIP = sa.table("m8flow_message_schema_ownership", sa.column("table_name"), sa.column("creation_marker"))


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        marker = f"ck_message_schema_{uuid4().hex}"
        bind.execute(_OWNERSHIP.delete().where(_OWNERSHIP.c.table_name == _TABLE))
        op.create_table(
            _TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("m8f_tenant_id", sa.String(255), sa.ForeignKey("m8flow_tenant.id"), nullable=False),
            sa.Column("process_instance_id", sa.Integer(), nullable=False),
            sa.Column("task_run_id", sa.String(36), nullable=False),
            sa.Column("attempt_number", sa.Integer(), nullable=False),
            sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("user.id")),
            sa.Column("request_metadata", sa.JSON()),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            sa.Column("outcome", sa.String(20), nullable=False),
            sa.Column("failure_type", sa.String(255)),
            sa.Column("failure_message", sa.String(4000)),
            sa.ForeignKeyConstraint(
                ["m8f_tenant_id", "process_instance_id"],
                ["process_instance.m8f_tenant_id", "process_instance.id"],
                ondelete="CASCADE",
                name="m8f_task_retry_instance_fk",
            ),
            sa.UniqueConstraint(
                "m8f_tenant_id", "task_run_id", "attempt_number", name="m8f_task_retry_run_attempt_key"
            ),
            sa.CheckConstraint("attempt_number > 0", name="m8f_task_retry_positive_attempt"),
            sa.CheckConstraint("outcome IN ('running', 'succeeded', 'failed')", name="m8f_task_retry_outcome"),
            sa.CheckConstraint("m8f_tenant_id IS NOT NULL", name=marker),
        )
        op.create_index("ix_task_retry_attempt_m8f_tenant_id", _TABLE, ["m8f_tenant_id"])
        op.create_index(
            "m8f_task_retry_instance_run", _TABLE, ["m8f_tenant_id", "process_instance_id", "task_run_id"]
        )
        bind.execute(_OWNERSHIP.insert().values(table_name=_TABLE, creation_marker=marker))

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE task_retry_attempt ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE task_retry_attempt FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS task_retry_attempt_tenant_isolation ON task_retry_attempt")
        op.execute(
            "CREATE POLICY task_retry_attempt_tenant_isolation ON task_retry_attempt "
            "USING (m8f_tenant_id = current_setting('app.current_tenant', true)) "
            "WITH CHECK (m8f_tenant_id = current_setting('app.current_tenant', true))"
        )
        op.execute("DROP POLICY IF EXISTS task_retry_attempt_super_admin_select ON task_retry_attempt")
        op.execute(
            "CREATE POLICY task_retry_attempt_super_admin_select ON task_retry_attempt FOR SELECT "
            "USING (current_setting('app.bypass_rls', true) = 'on')"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(_TABLE) or not inspector.has_table(_OWNERSHIP.name):
        return
    marker = bind.scalar(sa.select(_OWNERSHIP.c.creation_marker).where(_OWNERSHIP.c.table_name == _TABLE))
    if marker and any(check["name"] == marker for check in inspector.get_check_constraints(_TABLE)):
        op.drop_table(_TABLE)
        bind.execute(_OWNERSHIP.delete().where(_OWNERSHIP.c.table_name == _TABLE))
