# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The PostgreSQL schema Alembic builds must match the pinned core ORM.

A new core wheel that adds a column, table, index, or constraint, or changes a
type or nullability, needs a host migration. Without one, core's queries fail
at runtime on PostgreSQL. This compares the database migrated to ``head``
against core's metadata, limited to core-owned tables.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy.orm import Session

_CORE_RELEASE_TABLES = {
    "conditional_start", "conditional_start_state", "process_model_fact",
    "process_model_fact_log", "process_model_fact_source", "signal_start_progress", "task_retry_attempt",
}
_TASK_SEARCH_TABLES = {"task_search_configuration", "task_search_variable"}

# Known, reviewed differences between core's ORM and the host-migrated schema.
# (kind, table, columns). Anything else on a core table fails the test.
KNOWN_DIFFERENCES = {
    # Host migration adds an expression index for command-aware target identity.
    ("remove_index", "permission_target", ("resource_type", "resource_id", "<expr>")),
    # The host enforces one task completion event per tenant, instance, and task GUID.
    ("remove_index", "process_instance_event", ("m8f_tenant_id", "process_instance_id", "task_guid")),
    # Host migration adds the tenant-scoped process run statistics index.
    ("remove_index", "process_instance", ("m8f_tenant_id", "process_model_identifier", "started_at")),
    # Host migration adds the index behind the host's search by business key.
    ("remove_index", "process_instance", ("m8f_tenant_id", "business_key")),
    # Host and core name the same unique process GUID constraint differently.
    ("remove_constraint", "bpmn_process", ("guid",)),
    ("add_constraint", "bpmn_process", ("guid",)),
    # Host keeps the pre-0.2.1 (username, service) uniqueness the core ORM omits.
    ("remove_constraint", "user", ("username", "service")),
    # Core declares UniqueConstraint(work_item_id, user_id); the host schema
    # enforces the same pair as the primary key (pk_work_item_user).
    ("add_constraint", "work_item_user", ("work_item_id", "user_id")),
}


def _signature(item: tuple) -> tuple[str, str, tuple[str, ...]] | None:
    kind = item[0]
    if kind in {"add_table", "remove_table"}:
        return kind, item[1].name, ()
    if kind in {"add_column", "remove_column"}:
        return kind, item[2], (item[3].name,)
    if kind.startswith("modify_"):
        return kind, item[2], (item[3],)
    if kind in {"add_index", "remove_index", "add_constraint", "remove_constraint"}:
        obj = item[1]
        columns = tuple(
            getattr(expr, "name", None) or "<expr>" for expr in getattr(obj, "expressions", None) or obj.columns
        )
        return kind, obj.table.name, columns
    if kind in {"add_fk", "remove_fk"}:
        fk = item[1]
        return kind, fk.parent.name, tuple(c.name for c in fk.columns)
    return None


def test_migrated_postgres_schema_matches_core_orm(admin_engine):
    from m8flow_core.models.base import Base as CoreBase

    from m8flow_backend.db import alembic_target_metadata

    alembic_target_metadata()  # registers every core model on CoreBase.metadata
    core_tables = set(CoreBase.metadata.tables)
    assert {"process_instance", "work_item", "task", "scheduler_job", *_TASK_SEARCH_TABLES} <= core_tables

    with admin_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diffs = compare_metadata(context, CoreBase.metadata)
        ownership = sa.table(
            "m8flow_message_schema_ownership", sa.column("table_name"), sa.column("creation_marker"),
        )
        creation_markers = {
            name: marker for name, marker in conn.execute(sa.select(ownership)) if name in core_tables
        }

    # Upstream forward migrations converge journal foreign keys to the core
    # contract, so no journal-specific schema differences are expected.
    known_differences = KNOWN_DIFFERENCES.copy()

    found = set()
    found_creation_markers = set()
    unexplained = []
    for diff in diffs:
        for item in diff if isinstance(diff, list) else [diff]:
            if item[0] == "remove_constraint" and isinstance(item[1], sa.CheckConstraint):
                check = item[1]
                if check.name == creation_markers.get(check.table.name):
                    assert str(check.sqltext).replace("(", "").replace(")", "").strip() == "m8f_tenant_id IS NOT NULL"
                    found_creation_markers.add(check.table.name)
                    continue
            signature = _signature(item)
            if signature is None:
                unexplained.append(repr(item))
                continue
            if signature[1] not in core_tables:
                continue  # host-owned tables are not described by core metadata
            if signature in known_differences:
                found.add(signature)
            else:
                unexplained.append(f"{signature}: {item!r}")

    assert unexplained == [], "core ORM and migrated schema differ:\n" + "\n".join(unexplained)
    # A known difference that disappears means the allowlist entry is stale.
    assert found == known_differences
    assert found_creation_markers == creation_markers.keys()


def test_runtime_role_cannot_bypass_rls(migrated_database):
    """The suite's isolation claims rest on the host role being subject to RLS."""
    engine = sa.create_engine(migrated_database.runtime_uri)
    try:
        with engine.connect() as conn:
            superuser, bypass = conn.execute(
                sa.text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).one()
            rls_tables = set(
                conn.execute(sa.text("SELECT relname FROM pg_class WHERE relrowsecurity")).scalars()
            )
    finally:
        engine.dispose()
    assert (superuser, bypass) == (False, False)
    assert {
        "process_instance", "work_item", "work_item_user", "task", "scheduler_job", "json_data",
        "signal_subscription", "compensation_record", "message_subscription", "message_delivery_receipt",
        *_CORE_RELEASE_TABLES,
        *_TASK_SEARCH_TABLES,
    } <= rls_tables


def _seed_signal_deliveries(connection, metadata, tenant_id, now):
    definitions = metadata.tables["bpmn_process_definition"]
    publications = metadata.tables["signal_publication"]
    subscriptions = metadata.tables["signal_subscription"]
    deliveries = metadata.tables["signal_delivery"]
    progress = metadata.tables["signal_start_progress"]
    definition_id = connection.scalar(definitions.insert().values(
        m8f_tenant_id=tenant_id, process_xml_digest="test", bpmn_identifier="test", properties_json={},
    ).returning(definitions.c.id))
    publication_id = connection.scalar(publications.insert().values(
        m8f_tenant_id=tenant_id, occurrence_id="test", signal_name="test", payload_json={}, published_at=now,
    ).returning(publications.c.id))
    for prefix in ("parallel-start", "multiple-start", "start"):
        subscription_id = connection.scalar(subscriptions.insert().values(
            m8f_tenant_id=tenant_id, subscription_key=f"{prefix}:test", signal_name="test", kind="start",
            definition_id=definition_id, task_spec_name="test-start", created_at=now,
        ).returning(subscriptions.c.id))
        connection.execute(deliveries.insert().values(
            m8f_tenant_id=tenant_id, publication_id=publication_id, subscription_id=subscription_id, retry_at=now,
        ))
        if prefix == "parallel-start":
            connection.execute(progress.insert().values(
                m8f_tenant_id=tenant_id, subscription_id=subscription_id, publication_id=publication_id,
            ))


def test_upgrade_from_data_store_revision_and_back(admin_engine, migrated_database, monkeypatch, tmp_path):
    from m8flow_core.models import Base

    from m8flow_backend.catalog import versions
    from m8flow_backend.identity import ensure_tenant
    from m8flow_backend.models.data_store import DataStoreModel

    schema = f"core_release_{uuid4().hex}"
    quoted_schema = admin_engine.dialect.identifier_preparer.quote(schema)
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE SCHEMA {quoted_schema}"))

    engine = sa.create_engine(admin_engine.url.update_query_dict({"options": f"-c search_path={schema}"}))
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    tenant_ids = ("m8flow", "second-tenant")
    stores = DataStoreModel.__table__
    jobs = Base.metadata.tables["scheduler_job"]
    registry = Base.metadata.tables["signal_registry_state"]
    subscriptions = Base.metadata.tables["signal_subscription"]
    progress = Base.metadata.tables["signal_start_progress"]
    runtime_user = sa.engine.make_url(migrated_database.runtime_uri).username
    quoted_user = admin_engine.dialect.identifier_preparer.quote(runtime_user)
    now = datetime.now(UTC)
    stamp = sa.text("SELECT version_num FROM alembic_version_m8flow")
    sample = Path(__file__).resolve().parents[3] / "docs/examples/signal-starts/receive-both-signals.bpmn"
    contents = versions.snapshot({sample.name: sample.read_bytes()}, primary=sample.name)

    def active_starts():
        with engine.connect() as connection:
            return connection.execute(sa.select(
                subscriptions.c.m8f_tenant_id, subscriptions.c.process_model_identifier,
                subscriptions.c.signal_name,
            ).where(subscriptions.c.active.is_(True))).all()

    try:
        command.upgrade(cfg, "persistent_data_stores")
        with Session(engine) as session, session.begin():
            assert _TASK_SEARCH_TABLES.isdisjoint(sa.inspect(session.connection()).get_table_names())
            # The squashed root uses current metadata. Restore the old layout
            # before exercising the forward revisions on this database.
            for name in sorted(_CORE_RELEASE_TABLES):
                Base.metadata.tables[name].drop(session.connection())
            session.execute(sa.text("ALTER TABLE work_item DROP COLUMN claimed_at"))
            session.execute(sa.text("ALTER TABLE process_instance_event DROP COLUMN assignment"))
            for tenant_id in tenant_ids:
                ensure_tenant(session, tenant_id=tenant_id)
                for model_id, status in (("signals/enabled", "published"), ("signals/draft", "draft")):
                    versions.initialize(session, tenant_id, model_id, contents, status=status, display_name=model_id)
                session.execute(stores.insert().values(
                    m8f_tenant_id=tenant_id, store_key="shared", document={"tenant": tenant_id},
                    version=1, created_at=now, updated_at=now,
                ))
        command.upgrade(cfg, "head")
        expected_starts = sorted(
            (tenant_id, "signals/enabled", signal_name)
            for tenant_id in tenant_ids for signal_name in ("New customer", "Customer profile ready")
        )
        assert sorted(active_starts()) == expected_starts
        command.downgrade(cfg, "core_signal_start_progress")
        assert sorted(active_starts()) == expected_starts
        command.upgrade(cfg, "head")
        assert sorted(active_starts()) == expected_starts
        with engine.begin() as connection:
            inspector = sa.inspect(connection)
            assert _CORE_RELEASE_TABLES | _TASK_SEARCH_TABLES <= set(inspector.get_table_names())
            assert connection.scalars(stamp).all() == ["process_instance_business_key"]
            assert "claimed_at" in {column["name"] for column in inspector.get_columns("work_item")}
            assert "assignment" in {column["name"] for column in inspector.get_columns("process_instance_event")}
            assert {index["name"] for index in inspector.get_indexes("task_retry_attempt")} == {
                "ix_task_retry_attempt_m8f_tenant_id", "m8f_task_retry_instance_run", "m8f_task_retry_run_attempt_key",
            }
            assert set(connection.scalars(sa.text(
                "SELECT policyname FROM pg_policies WHERE schemaname = current_schema() "
                "AND tablename = 'task_retry_attempt'"
            ))) == {"task_retry_attempt_tenant_isolation", "task_retry_attempt_super_admin_select"}
            for tenant_id in tenant_ids:
                assert connection.scalar(sa.select(registry.c.version).where(registry.c.m8f_tenant_id == tenant_id)) == 2
                for job_type in ("conditional_start_occurrence", "conditional_start_hold", "fact_source_poll", "timer_start"):
                    connection.execute(jobs.insert().values(
                        m8f_tenant_id=tenant_id, job_key=job_type, job_type=job_type, run_at=now,
                        created_at=now, updated_at=now,
                    ))
                _seed_signal_deliveries(connection, Base.metadata, tenant_id, now)
            connection.execute(sa.text(f"GRANT USAGE ON SCHEMA {quoted_schema} TO {quoted_user}"))
            connection.execute(sa.text(f"GRANT SELECT ON signal_start_progress TO {quoted_user}"))
        with engine.begin() as connection:
            connection.execute(sa.text(f"SET LOCAL ROLE {quoted_user}"))
            for tenant_id in tenant_ids:
                connection.execute(sa.text("SELECT set_config('app.current_tenant', :id, true)"), {"id": tenant_id})
                assert connection.scalars(sa.select(progress.c.m8f_tenant_id)).all() == [tenant_id]

        command.downgrade(cfg, "core_conditional_start_schema@merge_message_runtime_schema")
        with engine.connect() as connection:
            assert connection.scalars(stamp).all() == ["persistent_data_stores"]
            inspector = sa.inspect(connection)
            assert (_CORE_RELEASE_TABLES | _TASK_SEARCH_TABLES).isdisjoint(inspector.get_table_names())
            assert "claimed_at" not in {column["name"] for column in inspector.get_columns("work_item")}
            assert "assignment" not in {column["name"] for column in inspector.get_columns("process_instance_event")}
            assert dict(connection.execute(sa.select(stores.c.m8f_tenant_id, stores.c.document)).tuples().all()) == {
                tenant_id: {"tenant": tenant_id} for tenant_id in tenant_ids
            }
            assert connection.execute(
                sa.select(registry.c.m8f_tenant_id, registry.c.version).order_by(registry.c.m8f_tenant_id)
            ).all() == [(tenant_id, 1) for tenant_id in tenant_ids]
            assert connection.execute(
                sa.select(jobs.c.m8f_tenant_id, jobs.c.job_type).order_by(jobs.c.m8f_tenant_id)
            ).all() == [(tenant_id, "timer_start") for tenant_id in tenant_ids]
            deliveries = Base.metadata.tables["signal_delivery"]
            signal_states = {
                (tenant, key): (active, status)
                for tenant, key, active, status in connection.execute(
                    sa.select(subscriptions.c.m8f_tenant_id, subscriptions.c.subscription_key,
                              subscriptions.c.active, deliveries.c.status).join(deliveries)
                )
            }
            assert signal_states == {
                (tenant_id, f"{prefix}:test"): (prefix == "start", "pending" if prefix == "start" else "skipped")
                for tenant_id in tenant_ids
                for prefix in ("parallel-start", "multiple-start", "start")
            }
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.text(f"DROP SCHEMA {quoted_schema} CASCADE"))
