# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from m8flow_backend.catalog import default_bpmn_xml, versions
from m8flow_backend.identity import ensure_tenant
from m8flow_backend.models.process_model_version import (
    ProcessInstanceCalledReleases,
    ProcessModelRelease,
    ProcessModelState,
)


def test_catalog_migration_rolls_back_and_retries_with_postgres_rls(admin_engine, migrated_database, monkeypatch, tmp_path):
    runtime_url = sa.engine.make_url(migrated_database.runtime_uri)
    schema = f"catalog_import_{uuid4().hex}"
    quote = admin_engine.dialect.identifier_preparer.quote
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE SCHEMA {quote(schema)} AUTHORIZATION {quote(runtime_url.username)}"))

    engine = sa.create_engine(runtime_url.update_query_dict({"options": f"-c search_path={schema}"}))
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    previous = "fbcad9e02138"
    tenants = ("m8flow", "second-tenant")
    model_id = "test/review"
    tables = (ProcessInstanceCalledReleases.__table__, ProcessModelRelease.__table__, ProcessModelState.__table__)
    stamp = sa.text("SELECT version_num FROM alembic_version_m8flow")
    set_tenant = sa.text("SELECT set_config('app.current_tenant', :tenant, true)")
    current_tenant = sa.text("SELECT current_setting('app.current_tenant', true)")

    try:
        command.upgrade(cfg, previous)
        with engine.begin() as connection:
            assert connection.execute(sa.text(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )).one() == (False, False)
            # The squashed root builds from current ORM metadata. Start with
            # the schema deployed by the predecessor before version tables existed.
            for table in tables:
                table.drop(connection, checkfirst=True)
        with Session(engine) as session, session.begin():
            for tenant_id in tenants:
                ensure_tenant(session, tenant_id=tenant_id)
                folder = tmp_path / tenant_id / model_id
                folder.mkdir(parents=True)
                (folder / "review.bpmn").write_text(default_bpmn_xml(process_id="review"), encoding="utf-8")

        import_legacy = versions.import_legacy

        def fail_second_import(session, tenant_id, identifier):
            assert session.scalar(current_tenant) == tenant_id
            model = import_legacy(session, tenant_id, identifier)
            if tenant_id == tenants[-1]:
                assert model is not None
                raise ValueError("injected second tenant failure")
            return model

        def clear_tenant_at_session_start(_session, _transaction, connection):
            assert connection.scalar(current_tenant) == tenants[0]
            connection.execute(set_tenant, {"tenant": ""})

        sa.event.listen(Session, "after_begin", clear_tenant_at_session_start)
        try:
            with pytest.raises(RuntimeError, match="while preparing the tenant import") as exc:
                command.upgrade(cfg, "head")
            assert isinstance(exc.value.__cause__, RuntimeError)
            assert "PostgreSQL tenant context does not match" in str(exc.value.__cause__)
        finally:
            sa.event.remove(Session, "after_begin", clear_tenant_at_session_start)

        with monkeypatch.context() as patch:
            patch.setattr(versions, "import_legacy", fail_second_import)
            with pytest.raises(RuntimeError, match="tenant 'second-tenant' while importing model 'test/review'") as exc:
                command.upgrade(cfg, "head")
        assert isinstance(exc.value.__cause__, ValueError)
        with engine.connect() as connection:
            assert connection.scalar(stamp) == previous
            assert {table.name for table in tables}.isdisjoint(sa.inspect(connection).get_table_names())

        command.upgrade(cfg, "head")
        with Session(engine) as session, session.begin():
            assert session.scalar(stamp) == ScriptDirectory.from_config(cfg).get_current_head()
            assert session.scalars(sa.select(ProcessModelState)).all() == []
            assert session.scalars(sa.select(ProcessModelRelease)).all() == []
            for tenant_id in tenants:
                session.execute(set_tenant, {"tenant": tenant_id})
                model, = session.scalars(sa.select(ProcessModelState))
                release, = session.scalars(sa.select(ProcessModelRelease))
                assert model.m8f_tenant_id == release.m8f_tenant_id == tenant_id
                assert model.model_id == release.model_id == model_id
                assert model.status == "published"
                assert model.latest_version == release.version == 1
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.schema.DropSchema(schema, cascade=True))


# Published but never deployed: it uses a signal, starts on a timer, and calls a process in another model.
TIMER_CALLER = b"""<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" id="Definitions" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="timer_caller" isExecutable="true">
    <bpmn:startEvent id="Timer"><bpmn:timerEventDefinition>
      <bpmn:timeCycle xsi:type="bpmn:tFormalExpression">"R/2099-01-01T00:00:00Z/P1D"</bpmn:timeCycle>
    </bpmn:timerEventDefinition></bpmn:startEvent>
    <bpmn:sequenceFlow id="f1" sourceRef="Timer" targetRef="Call" />
    <bpmn:callActivity id="Call" calledElement="process_in_another_model" />
    <bpmn:sequenceFlow id="f2" sourceRef="Call" targetRef="Throw" />
    <bpmn:intermediateThrowEvent id="Throw">
      <bpmn:signalEventDefinition signalRef="Signal" />
    </bpmn:intermediateThrowEvent>
    <bpmn:sequenceFlow id="f3" sourceRef="Throw" targetRef="Finish" />
    <bpmn:endEvent id="Finish" />
  </bpmn:process>
  <bpmn:signal id="Signal" name="Caller finished" />
</bpmn:definitions>"""

# Published but never deployed, and core rejects it: the service task has no operator.
REJECTED = b"""<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  id="Definitions" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="rejected" isExecutable="true">
    <bpmn:startEvent id="Begin"><bpmn:signalEventDefinition signalRef="Signal" /></bpmn:startEvent>
    <bpmn:sequenceFlow id="f1" sourceRef="Begin" targetRef="Task_Service" />
    <bpmn:serviceTask id="Task_Service" name="Service Task" />
    <bpmn:sequenceFlow id="f2" sourceRef="Task_Service" targetRef="Finish" />
    <bpmn:endEvent id="Finish" />
  </bpmn:process>
  <bpmn:signal id="Signal" name="New customer" />
</bpmn:definitions>"""


@pytest.mark.parametrize("transactional_ddl", [True, False], ids=["one-transaction", "commit-per-step"])
def test_upgrade_registers_signal_starts_beside_an_unfinished_instance(
    admin_engine, monkeypatch, tmp_path, transactional_ddl
):
    """The Signal Start backfill needs the final schema, not the one at its place in the chain.

    The first time core builds a tenant's signal registry it saves every unfinished
    instance again, which reads tables and columns that later revisions add.
    ``commit-per-step`` is how Alembic upgrades MySQL and MariaDB.
    """
    from alembic.runtime.environment import EnvironmentContext

    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel
    from m8flow_core.models.signals import SignalRegistryStateModel, SignalSubscriptionModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.catalog import versioned
    from m8flow_backend.db import reset_engine

    from .support import provision_member, save_model, tenant_session

    schema = f"signal_backfill_{uuid4().hex}"
    quoted_schema = admin_engine.dialect.identifier_preparer.quote(schema)
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE SCHEMA {quoted_schema}"))
    engine = sa.create_engine(admin_engine.url.update_query_dict({"options": f"-c search_path={schema}"}))
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    previous = "merge_message_runtime_schema"
    stamp = sa.text("SELECT version_num FROM alembic_version_m8flow")
    waiting, idle = "waiting-tenant", "idle-tenant"
    sample = Path(__file__).resolve().parents[3] / "docs/examples/signal-starts/receive-signal-a.bpmn"
    contents = versions.snapshot({sample.name: sample.read_bytes()}, primary=sample.name)

    try:
        command.upgrade(cfg, "head")
        reset_engine()
        create_app()
        with tenant_session(waiting) as session:
            editor_id = provision_member(session, tenant_id=waiting, role="editor").id
            save_model(
                session, tenant_id=waiting, user_id=editor_id, path="invoices/approval",
                fixture="invoice_approval_poc.bpmn",
            )
        with tenant_session(waiting) as session:
            instance = workflow.start(
                session, tenant_id=waiting, user_id=editor_id, process_model_identifier="invoices/approval"
            )
            before = (instance.id, instance.status)
        with tenant_session(idle) as session:
            editor_id = provision_member(session, tenant_id=idle, role="editor").id
            for model_id in ("signals/deployed", "signals/paused"):
                model = versions.initialize(
                    session, idle, model_id, contents, status="draft", display_name=model_id
                )
                versioned.publish(session, model, user_id=editor_id, username="editor")
            versioned.set_status(session, model, "paused", user_id=editor_id, username="editor")
        reset_engine()

        # Downgrading, rather than dropping named objects, also removes what future revisions add.
        command.downgrade(cfg, previous)
        with Session(engine) as session, session.begin():
            assert session.scalars(stamp).all() == [previous]
            assert not sa.inspect(session.connection()).has_table("task_search_configuration")
            for tenant_id in (waiting, idle):
                versions.initialize(
                    session, tenant_id, "signals/receiver", contents, status="published", display_name="Receiver"
                )
            versions.initialize(
                session, idle, "timers/caller", versions.snapshot({"caller.bpmn": TIMER_CALLER}, primary="caller.bpmn"),
                status="published", display_name="Timer caller",
            )
            # The upgrade must leave this one out and still register the others.
            versions.initialize(
                session, idle, "samples/rejected", versions.snapshot({"rejected.bpmn": REJECTED}, primary="rejected.bpmn"),
                status="published", display_name="Rejected",
            )
            # The waiting instance predates the signal registry, as in a database first used on 2.0.
            for table in (SignalSubscriptionModel, SignalRegistryStateModel):
                session.execute(sa.delete(table).where(table.m8f_tenant_id == waiting))
            # The idle tenant has active starts for both models, whose definitions
            # match their release only by its version reference.
            session.execute(sa.update(SignalSubscriptionModel).values(active=True))
            session.execute(sa.update(BpmnProcessDefinitionModel).where(
                BpmnProcessDefinitionModel.m8f_tenant_id == idle,
            ).values(process_xml_digest=sa.func.concat("older-", BpmnProcessDefinitionModel.id)))

        configure = EnvironmentContext.configure
        monkeypatch.setattr(EnvironmentContext, "configure", lambda self, *args, **options: configure(
            self, *args, **{**options, "transactional_ddl": transactional_ddl}
        ))
        with pytest.raises(RuntimeError, match="alembic upgrade head"):
            command.upgrade(cfg, "task_assignment")
        with engine.connect() as connection:
            assert connection.scalars(stamp).all() == [previous]

        for _ in range(2):  # the second upgrade must add nothing
            command.upgrade(cfg, "head")
            with Session(engine) as session:
                assert session.scalar(stamp) == ScriptDirectory.from_config(cfg).get_current_head()
                assert sorted(session.execute(sa.select(
                    SignalSubscriptionModel.m8f_tenant_id, SignalSubscriptionModel.process_model_identifier,
                    SignalSubscriptionModel.signal_name,
                ).where(SignalSubscriptionModel.active.is_(True))).tuples()) == [
                    (idle, "signals/deployed", "New customer"),
                    (idle, "signals/receiver", "New customer"),
                    (waiting, "signals/receiver", "New customer"),
                ]
                assert session.execute(
                    sa.select(BpmnProcessDefinitionModel.m8f_tenant_id, SchedulerJobModel.job_type)
                    .join(SchedulerJobModel, SchedulerJobModel.bpmn_process_definition_id == BpmnProcessDefinitionModel.id)
                    .where(BpmnProcessDefinitionModel.bpmn_identifier == "timer_caller")
                ).tuples().all() == [(idle, "timer_start")]
                instance = session.scalars(sa.select(ProcessInstanceModel)).one()
                assert (instance.id, instance.status) == before
    finally:
        reset_engine()
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.schema.DropSchema(schema, cascade=True))


def test_upgrade_waits_for_the_running_release_before_it_locks_tables(admin_engine, monkeypatch, tmp_path):
    """A running release locks a tenant and then uses its tables, on every start and scheduler poll.

    The upgrade needs both too. Taking them in the other order makes the two wait for each other.
    """
    schema = f"upgrade_locks_{uuid4().hex}"
    quoted_schema = admin_engine.dialect.identifier_preparer.quote(schema)
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE SCHEMA {quoted_schema}"))
    engine = sa.create_engine(admin_engine.url.update_query_dict({"options": f"-c search_path={schema}"}))
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    tenant_id = f"busy-{uuid4().hex}"
    waiting = sa.text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )

    try:
        command.upgrade(cfg, "head")
        with Session(engine) as session, session.begin():
            ensure_tenant(session, tenant_id=tenant_id)
        command.downgrade(cfg, "merge_message_runtime_schema")

        with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as running_release:
            versions.lock_tenant(running_release, tenant_id)
            upgrade = pool.submit(command.upgrade, cfg, "head")
            deadline = time.monotonic() + 60
            with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                while not connection.scalar(waiting):
                    assert not upgrade.done() and time.monotonic() < deadline, "the upgrade did not wait"
                    time.sleep(0.05)
            running_release.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
            assert running_release.scalar(sa.text("SELECT count(*) FROM work_item")) == 0
            running_release.commit()
            upgrade.result(timeout=60)

        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT version_num FROM alembic_version_m8flow")) == (
                ScriptDirectory.from_config(cfg).get_current_head()
            )
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.schema.DropSchema(schema, cascade=True))
