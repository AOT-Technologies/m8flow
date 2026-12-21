# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Apply the core task assignment columns in host-managed databases."""

import sqlalchemy as sa
from alembic import op

revision = "task_assignment"
down_revision = "host_signal_start_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from m8flow_core.models import Base

    if (
        "claimed_at" not in Base.metadata.tables["work_item"].columns
        or "assignment" not in Base.metadata.tables["process_instance_event"].columns
    ):
        raise RuntimeError("Install the m8flow-core release with task assignment support before upgrading.")
    inspector = sa.inspect(op.get_bind())
    if "claimed_at" not in {column["name"] for column in inspector.get_columns("work_item")}:
        op.add_column("work_item", sa.Column("claimed_at", sa.DateTime(timezone=True)))
    if "assignment" not in {
        column["name"] for column in inspector.get_columns("process_instance_event")
    }:
        op.add_column("process_instance_event", sa.Column("assignment", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("process_instance_event", "assignment")
    op.drop_column("work_item", "claimed_at")
