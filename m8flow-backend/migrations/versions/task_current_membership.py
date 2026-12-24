# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Track outside-lane ownership and backfill claim timestamps."""

import sqlalchemy as sa
from alembic import op

revision = "task_current_membership"
down_revision = "process_instance_cancellation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from m8flow_core.models import Base

    if (
        "owner_assigned_outside_lane" not in Base.metadata.tables["work_item"].columns
        or "directory_managed_lanes"
        not in Base.metadata.tables["m8flow_tenant"].columns
    ):
        raise RuntimeError(
            "Install the core release supporting current task membership before upgrading."
        )
    inspector = sa.inspect(op.get_bind())
    if "owner_assigned_outside_lane" not in {
        column["name"] for column in inspector.get_columns("work_item")
    }:
        op.add_column(
            "work_item",
            sa.Column(
                "owner_assigned_outside_lane",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
    if "directory_managed_lanes" not in {
        column["name"] for column in inspector.get_columns("m8flow_tenant")
    }:
        op.add_column(
            "m8flow_tenant",
            sa.Column(
                "directory_managed_lanes",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
    tenant = sa.table(
        "m8flow_tenant", sa.column("directory_managed_lanes", sa.Boolean())
    )
    op.execute(tenant.update().values(directory_managed_lanes=True))
    item = sa.table(
        "work_item",
        sa.column("m8f_tenant_id", sa.String()),
        sa.column("actual_owner_id", sa.Integer()),
        sa.column("claimed_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("completed", sa.Boolean()),
    )
    bind = op.get_bind()
    tenant_ids = bind.execute(sa.text("SELECT id FROM m8flow_tenant")).scalars().all()
    postgres = bind.dialect.name == "postgresql"
    previous_tenant = (
        bind.scalar(sa.text("SELECT current_setting('app.current_tenant', true)"))
        if postgres
        else None
    )
    set_tenant = sa.text("SELECT set_config('app.current_tenant', :tenant_id, true)")
    try:
        for tenant_id in tenant_ids:
            if postgres:
                bind.execute(set_tenant, {"tenant_id": tenant_id})
            op.execute(
                item.update()
                .where(
                    item.c.m8f_tenant_id == tenant_id,
                    item.c.completed.is_(False),
                    item.c.actual_owner_id.is_not(None),
                    item.c.claimed_at.is_(None),
                    item.c.updated_at.is_not(None),
                )
                .values(claimed_at=item.c.updated_at)
            )
    finally:
        if postgres:
            bind.execute(set_tenant, {"tenant_id": previous_tenant or ""})


def downgrade() -> None:
    op.drop_column("m8flow_tenant", "directory_managed_lanes")
    op.drop_column("work_item", "owner_assigned_outside_lane")
