# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Ownership and exact FK-layout regressions for the core schema handoff."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory


# Synthetic historical namespace used only by migration fixtures.
_LEGACY_CORE_MARKER = "m8f_1_message_correlation"


def _revision(name):
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[3] / "migrations"))
    return scripts.get_revision(name).module


@pytest.fixture
def message_schema_baseline(db_engine):
    from m8flow_core.models import Base

    revision = _revision("core_message_schema")
    with db_engine.begin() as connection:
        # The live ORM includes a later table that references both signal parents.
        Base.metadata.tables["signal_start_progress"].drop(connection)
        for name in reversed(revision.TABLES):
            Base.metadata.tables[name].drop(connection)
    return db_engine


@pytest.mark.parametrize("core_marker", ["k2l3m4n5o6p7", "message_correlation", _LEGACY_CORE_MARKER])
@pytest.mark.parametrize("preexisting", [(), ("signal_publication", "message_delivery_receipt"), "all"])
def test_message_downgrade_preserves_adopted_tables_and_receipts(message_schema_baseline, preexisting, core_marker):
    from m8flow_core.models import Base

    revision = _revision("core_message_schema")
    if preexisting == "all":
        preexisting = revision.TABLES
    with message_schema_baseline.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        for name in preexisting:
            Base.metadata.tables[name].create(connection)
        connection.exec_driver_sql("CREATE TABLE m8flow_core_alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.execute(revision.VERSION.insert().values(version_num=core_marker))
        if "message_delivery_receipt" in preexisting:
            connection.execute(Base.metadata.tables["message_delivery_receipt"].insert().values(
                m8f_tenant_id="existing", delivery_id="keep-me", request_digest="a" * 64,
                delivered_at=datetime.now(UTC),
            ))
        revision.upgrade()
        revision.upgrade()  # Replay must not adopt its own tables as pre-existing.
        revision.downgrade()
        remaining = set(sa.inspect(connection).get_table_names())
        assert set(revision.TABLES) & remaining == set(preexisting)
        assert revision.OWNERSHIP.name not in remaining
        if "message_delivery_receipt" in preexisting:
            assert connection.scalar(sa.text("SELECT delivery_id FROM message_delivery_receipt")) == "keep-me"
        assert connection.scalar(sa.select(revision.VERSION.c.version_num)) == revision.BASELINE
        revision.upgrade()
        assert set(revision.TABLES) <= set(sa.inspect(connection).get_table_names())


@pytest.mark.parametrize("protected_by", ["ownership-table", "creation-check", "referenced-parent", "start-progress"])
def test_message_downgrade_keeps_tables_without_provenance_or_with_external_references(
    message_schema_baseline, protected_by,
):
    from m8flow_core.models import Base

    revision = _revision("core_message_schema")
    with message_schema_baseline.begin() as connection, Operations.context(MigrationContext.configure(connection)) as operations:
        connection.exec_driver_sql("CREATE TABLE m8flow_core_alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.execute(revision.VERSION.insert().values(version_num=revision.BASELINE))
        revision.upgrade()
        if protected_by == "ownership-table":
            operations.drop_table(revision.OWNERSHIP.name)
            expected = set(revision.TABLES)
        elif protected_by == "creation-check":
            # A stale row alone cannot claim ownership of a replacement table.
            operations.drop_table("message_delivery_receipt")
            Base.metadata.tables["message_delivery_receipt"].create(connection)
            expected = {"message_delivery_receipt"}
        elif protected_by == "referenced-parent":
            connection.exec_driver_sql(
                "CREATE TABLE runtime_reference (publication_id INTEGER REFERENCES signal_publication(id))"
            )
            expected = {"signal_publication"}
        else:
            Base.metadata.tables["signal_start_progress"].create(connection)
            expected = {"signal_publication", "signal_subscription"}
        revision.downgrade()
        assert set(revision.TABLES) & set(sa.inspect(connection).get_table_names()) == expected


def test_core_start_schema_preserves_adopted_facts(db_engine):
    from m8flow_core.models import Base

    message = _revision("core_message_schema")
    conditional = _revision("core_conditional_start_schema")
    progress = _revision("core_signal_start_progress")
    facts = Base.metadata.tables["process_model_fact"]
    with db_engine.begin() as connection, Operations.context(MigrationContext.configure(connection)) as operations:
        connection.exec_driver_sql("CREATE TABLE m8flow_core_alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.execute(message.VERSION.insert().values(version_num=message.BASELINE))
        operations.create_table(
            message.OWNERSHIP.name,
            sa.Column("table_name", sa.String(63), primary_key=True),
            sa.Column("creation_marker", sa.String(63), nullable=False),
        )
        for name in reversed(conditional.TABLES):
            if name != facts.name:
                Base.metadata.tables[name].drop(connection)
        Base.metadata.tables["signal_start_progress"].drop(connection)
        connection.execute(facts.insert().values(
            m8f_tenant_id="existing", process_model_identifier="group/model", fact_key="key",
            name="ready", value_json=True, updated_at=datetime.now(UTC), updated_by="test",
        ))

        conditional.upgrade()
        progress.upgrade()
        assert set(conditional.TABLES) | {"signal_start_progress"} <= set(sa.inspect(connection).get_table_names())
        progress.downgrade()
        conditional.downgrade()
        assert connection.scalar(sa.select(facts.c.name)) == "ready"


def test_conditional_start_upgrade_adds_missing_tables_and_preserves_existing_facts(db_engine):
    from m8flow_core.models import Base

    message_revision = _revision("core_message_schema")
    revision = _revision("core_conditional_start_schema")
    facts = Base.metadata.tables["process_model_fact"]
    with db_engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        connection.exec_driver_sql("CREATE TABLE m8flow_core_alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        connection.execute(message_revision.VERSION.insert().values(version_num=message_revision.BASELINE))
        message_revision.upgrade()
        for name in reversed(revision.TABLES):
            if name != facts.name:
                Base.metadata.tables[name].drop(connection)
        connection.execute(facts.insert().values(
            m8f_tenant_id="existing", process_model_identifier="group/model", fact_key="key",
            name="ready", value_json=True, updated_at=datetime.now(UTC), updated_by="test",
        ))

        revision.upgrade()
        assert set(revision.TABLES) <= set(sa.inspect(connection).get_table_names())
        revision.downgrade()
        assert set(revision.TABLES) & set(sa.inspect(connection).get_table_names()) == {facts.name}
        assert connection.scalar(sa.select(facts.c.name)) == "ready"
        revision.upgrade()
        assert set(revision.TABLES) <= set(sa.inspect(connection).get_table_names())
        assert connection.scalar(sa.select(facts.c.name)) == "ready"


@pytest.mark.parametrize(
    "layout", ["legacy", "composite", "both", "reordered", "split", "missing-tenant", "extra", "wrong-target"],
)
def test_compensation_adoption_accepts_only_complete_fk_layouts(db_engine, layout):
    revision = _revision("core_message_schema")
    historical = _revision("fa8b9c0d1e2f")
    metadata = sa.MetaData()
    sa.Table("m8flow_tenant", metadata, sa.Column("id", sa.String(255), primary_key=True))
    sa.Table(
        "process_instance", metadata, sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("m8f_tenant_id", sa.String(255)),
    )
    items = historical._journal_definitions()["compensation_scope"]
    table = sa.Table("compensation_scope", metadata, *items)
    for constraint in tuple(table.foreign_key_constraints):
        table.constraints.remove(constraint)
    if layout != "missing-tenant":
        table.append_constraint(sa.ForeignKeyConstraint(["m8f_tenant_id"], ["m8flow_tenant.id"]))
    if layout in {"legacy", "both", "extra"}:
        table.append_constraint(sa.ForeignKeyConstraint(["process_instance_id"], ["process_instance.id"]))
    if layout in {"composite", "both", "missing-tenant", "reordered", "wrong-target"}:
        columns = ["m8f_tenant_id", "process_instance_id"]
        targets = ["process_instance.m8f_tenant_id", "process_instance.id"]
        if layout == "reordered":
            columns.reverse()
            targets.reverse()
        if layout == "wrong-target":
            targets.reverse()
        table.append_constraint(sa.ForeignKeyConstraint(columns, targets))
    if layout == "split":
        table.append_constraint(sa.ForeignKeyConstraint(["m8f_tenant_id"], ["process_instance.m8f_tenant_id"]))
        table.append_constraint(sa.ForeignKeyConstraint(["process_instance_id"], ["process_instance.id"]))
    if layout == "extra":
        table.append_constraint(sa.ForeignKeyConstraint(["scope_id"], ["m8flow_tenant.id"]))
    with db_engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE compensation_scope")
        table.create(connection)
        if layout in {"legacy", "composite", "both", "reordered"}:
            revision._validate_journal_instance_keys(sa.inspect(connection), "compensation_scope")
        else:
            with pytest.raises(RuntimeError, match="expected foreign keys"):
                revision._validate_journal_instance_keys(sa.inspect(connection), "compensation_scope")
