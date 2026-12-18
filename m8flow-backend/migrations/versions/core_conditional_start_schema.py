# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Install the process model fact and conditional start tables from m8flow-core."""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from alembic import op


revision = "core_conditional_start_schema"
down_revision = "merge_message_runtime_schema"
branch_labels = None
depends_on = None

BASELINE = "k2l3m4n5o6p7"
# Standalone core Alembic names this schema change; the host marker stays at the baseline.
CORE_REVISION = "conditional_start_watcher"
VERSION = sa.table("m8flow_core_alembic_version", sa.column("version_num"))
# Parents first: conditional_start references bpmn_process_definition.
TABLES = (
    "conditional_start",
    "conditional_start_state",
    "process_model_fact",
    "process_model_fact_log",
    "process_model_fact_source",
)
# Provenance table created by the message schema revision; shared so downgrades
# drop only tables this revision created, never ones core installed itself.
OWNERSHIP = sa.table(
    "m8flow_message_schema_ownership",
    sa.column("table_name", sa.String(63)),
    sa.column("creation_marker", sa.String(63)),
)


def _enable_rls(table: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    quote = bind.dialect.identifier_preparer.quote
    target = quote(table)
    tenant_policy = quote(f"{table}_tenant_isolation")
    bypass_policy = quote(f"{table}_super_admin_select")
    tenant = "(m8f_tenant_id = current_setting('app.current_tenant', true))"
    bypass = "(current_setting('app.bypass_rls', true) = 'on')"
    op.execute(sa.DDL(f"ALTER TABLE {target} ENABLE ROW LEVEL SECURITY"))
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {tenant_policy} ON {target}"))
    op.execute(sa.DDL(
        f"CREATE POLICY {tenant_policy} ON {target} FOR ALL USING {tenant} WITH CHECK {tenant}"
    ))
    op.execute(sa.DDL(f"DROP POLICY IF EXISTS {bypass_policy} ON {target}"))
    op.execute(sa.DDL(f"CREATE POLICY {bypass_policy} ON {target} FOR SELECT USING {bypass}"))


def upgrade() -> None:
    from m8flow_core.models import Base

    bind = op.get_bind()
    if not all(name in Base.metadata.tables for name in TABLES):
        raise RuntimeError("Install the m8flow-core build with conditional start events before upgrading.")
    markers = bind.execute(sa.select(VERSION.c.version_num)).scalars().all()
    if len(markers) != 1 or markers[0] not in (BASELINE, CORE_REVISION):
        raise RuntimeError(f"Unexpected m8flow-core migration marker: {markers!r}")

    # Work on copies: the creation marker must not change the installed core ORM.
    copies = sa.MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(copies)
    for name in TABLES:
        if not sa.inspect(bind).has_table(name):
            marker = f"ck_message_schema_{uuid4().hex}"
            bind.execute(OWNERSHIP.delete().where(OWNERSHIP.c.table_name == name))
            table = copies.tables[name]
            table.append_constraint(sa.CheckConstraint("m8f_tenant_id IS NOT NULL", name=marker))
            table.create(bind)
            bind.execute(OWNERSHIP.insert().values(table_name=name, creation_marker=marker))
        _enable_rls(name)
    bind.execute(VERSION.update().values(version_num=BASELINE))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    markers = dict(bind.execute(sa.select(OWNERSHIP)).tuples().all())
    for name in reversed(TABLES):
        marker = markers.get(name)
        if marker and inspector.has_table(name) and any(
            check["name"] == marker for check in inspector.get_check_constraints(name)
        ):
            op.drop_table(name)
            bind.execute(OWNERSHIP.delete().where(OWNERSHIP.c.table_name == name))
