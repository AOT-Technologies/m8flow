# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Mirror the core business key migration, and index the host's search by key."""

import sqlalchemy as sa
from alembic import op

revision = "process_instance_business_key"
down_revision = "process_instance_cancellation"
branch_labels = None
depends_on = None

_TABLE = "process_instance"
_COLUMN = "business_key"
_INDEX = "uq_process_instance_active_business_key"
_LOOKUP_INDEX = "ix_process_instance_business_key"
_HOLDS_BUSINESS_KEY = sa.text(
    "business_key IS NOT NULL AND status NOT IN ('complete', 'terminated', 'cancelled')"
)
# The unique index can't serve a search by key: it leaves out finished instances.
_HAS_BUSINESS_KEY = sa.text("business_key IS NOT NULL")
_POSTGRESQL_FUNCTION = """
CREATE OR REPLACE FUNCTION process_instance_business_key_fixed() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A business key cannot be changed after the instance is created'
        USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql
"""
_POSTGRESQL_TRIGGER = """
CREATE TRIGGER process_instance_business_key_fixed
BEFORE UPDATE OF business_key ON process_instance FOR EACH ROW
WHEN (OLD.business_key IS DISTINCT FROM NEW.business_key)
EXECUTE FUNCTION process_instance_business_key_fixed()
"""
_SQLITE_TRIGGER = """
CREATE TRIGGER process_instance_business_key_fixed
BEFORE UPDATE OF business_key ON process_instance
WHEN OLD.business_key IS NOT NEW.business_key
BEGIN
    SELECT RAISE(ABORT, 'A business key cannot be changed after the instance is created');
END
"""


def _drop_trigger() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS process_instance_business_key_fixed ON process_instance")
    else:
        op.execute("DROP TRIGGER IF EXISTS process_instance_business_key_fixed")


def upgrade() -> None:
    # Fresh databases may already have the column and index via create_all().
    inspector = sa.inspect(op.get_bind())
    if _COLUMN not in {column["name"] for column in inspector.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(255), nullable=True))
    indexes = {index["name"] for index in inspector.get_indexes(_TABLE)}
    if _INDEX not in indexes:
        op.create_index(
            _INDEX,
            _TABLE,
            ["m8f_tenant_id", "process_model_identifier", _COLUMN],
            unique=True,
            postgresql_where=_HOLDS_BUSINESS_KEY,
            sqlite_where=_HOLDS_BUSINESS_KEY,
        )
    if _LOOKUP_INDEX not in indexes:
        op.create_index(
            _LOOKUP_INDEX,
            _TABLE,
            ["m8f_tenant_id", _COLUMN],
            postgresql_where=_HAS_BUSINESS_KEY,
            sqlite_where=_HAS_BUSINESS_KEY,
        )
    _drop_trigger()
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_POSTGRESQL_FUNCTION)
        op.execute(_POSTGRESQL_TRIGGER)
    else:
        op.execute(_SQLITE_TRIGGER)


def downgrade() -> None:
    _drop_trigger()
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS process_instance_business_key_fixed()")
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes(_TABLE)}
    for name in (_LOOKUP_INDEX, _INDEX):
        if name in indexes:
            op.drop_index(name, table_name=_TABLE)
    if _COLUMN in {column["name"] for column in inspector.get_columns(_TABLE)}:
        op.drop_column(_TABLE, _COLUMN)
