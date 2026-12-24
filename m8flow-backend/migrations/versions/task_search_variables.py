# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Store typed live and historical variable values for task search."""

import sqlalchemy as sa
from alembic import op

revision = "task_search_variables"
down_revision = "catalog_managed_signal_starts"
branch_labels = None
depends_on = None

TABLE = "task_search_variable"
CONFIGURATION = "task_search_configuration"
OWNERSHIP = sa.table(
    "m8flow_task_search_schema_ownership", sa.column("table_name", sa.String(63))
)


def _enable_rls(table: str) -> None:
    predicate = "(m8f_tenant_id = current_setting('app.current_tenant', true))"
    bypass = "(current_setting('app.bypass_rls', true) = 'on')"
    policies = set(
        op.get_bind().scalars(
            sa.text(
                "SELECT policyname FROM pg_policies WHERE schemaname = current_schema() AND tablename = :table"
            ),
            {"table": table},
        )
    )
    op.execute(sa.DDL(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    if f"{table}_tenant_isolation" not in policies:
        op.execute(
            sa.DDL(
                f"CREATE POLICY {table}_tenant_isolation ON {table} "
                f"FOR ALL USING {predicate} WITH CHECK {predicate}"
            )
        )
    if f"{table}_super_admin_select" not in policies:
        op.execute(
            sa.DDL(
                f"CREATE POLICY {table}_super_admin_select ON {table} FOR SELECT USING {bypass}"
            )
        )


def _create_configuration() -> None:
    op.create_table(
        CONFIGURATION,
        sa.Column(
            "m8f_tenant_id",
            sa.String(255),
            sa.ForeignKey("m8flow_tenant.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("process_model_identifier", sa.String(255), primary_key=True),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
    )


def _create_projection() -> None:
    op.create_table(
        TABLE,
        sa.Column("m8f_tenant_id", sa.String(255), primary_key=True),
        sa.Column("process_instance_id", sa.Integer(), primary_key=True),
        sa.Column("scope", sa.String(10), primary_key=True),
        sa.Column("task_guid", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(255), primary_key=True),
        sa.Column("process_model_identifier", sa.String(255), nullable=False),
        sa.Column("configuration_version", sa.String(32), nullable=False),
        sa.Column("field_key", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.Boolean(), nullable=False),
        sa.Column("string_value", sa.Text()),
        sa.Column("folded_value", sa.Text()),
        sa.Column("date_value", sa.String(27)),
        sa.Column("string_digest", sa.String(64)),
        sa.Column("number_value", sa.Numeric()),
        sa.Column("boolean_value", sa.Boolean()),
        sa.ForeignKeyConstraint(
            ["m8f_tenant_id", "process_instance_id"],
            ["process_instance.m8f_tenant_id", "process_instance.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_task_search_variable_model",
        TABLE,
        ["m8f_tenant_id", "process_model_identifier"],
    )
    for suffix, value_column in (
        ("number", "number_value"),
        ("date", "date_value"),
        ("string", "string_digest"),
        ("boolean", "boolean_value"),
    ):
        op.create_index(
            f"ix_task_search_variable_{suffix}",
            TABLE,
            ["m8f_tenant_id", "scope", "name", value_column],
        )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(OWNERSHIP.name):
        op.create_table(
            OWNERSHIP.name, sa.Column("table_name", sa.String(63), primary_key=True)
        )

    for table, create, required in (
        (
            CONFIGURATION,
            _create_configuration,
            {"m8f_tenant_id", "process_model_identifier", "fields", "version"},
        ),
        (
            TABLE,
            _create_projection,
            {
                "m8f_tenant_id",
                "process_instance_id",
                "scope",
                "task_guid",
                "name",
                "process_model_identifier",
                "configuration_version",
                "field_key",
                "snapshot",
                "string_value",
                "folded_value",
                "string_digest",
                "number_value",
                "boolean_value",
                "date_value",
            },
        ),
    ):
        if inspector.has_table(table):
            missing = required - {
                column["name"] for column in inspector.get_columns(table)
            }
            if missing:
                raise RuntimeError(
                    f"Existing {table} has an incompatible schema: missing {sorted(missing)}"
                )
        else:
            create()
            bind.execute(OWNERSHIP.insert().values(table_name=table))
        if bind.dialect.name == "postgresql":
            _enable_rls(table)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(OWNERSHIP.name):
        return
    created = set(bind.scalars(sa.select(OWNERSHIP.c.table_name)))
    for table in (TABLE, CONFIGURATION):
        if table in created:
            op.drop_table(table)
    op.drop_table(OWNERSHIP.name)
