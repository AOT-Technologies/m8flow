from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from m8flow_core import api
from m8flow_backend.errors import map_bpmn_error
from m8flow_backend.models.data_store import DataStoreModel
from m8flow_backend.workflow.data_stores import DatabaseDataStoreProvider

pytestmark = pytest.mark.skipif(not hasattr(api, "DataStoreContext"), reason="Requires the coordinated core wheel")


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'stores.db'}")
    DataStoreModel.__table__.create(engine)
    yield engine
    engine.dispose()


def context(session, tenant="tenant", key="ds"):
    return api.DataStoreContext(tenant, key, session, 1, 2, "task")


def test_committed_document_persists_across_sessions_and_is_tenant_scoped(engine):
    provider = DatabaseDataStoreProvider()
    with Session(engine) as session:
        assert provider.read(context(session)) == api.DataStoreSnapshot({}, 0)
        assert session.scalar(select(DataStoreModel)) is None
        provider.write(context(session), {"count": 1}, 0)
        session.commit()
    with Session(engine) as session:
        assert provider.read(context(session)) == api.DataStoreSnapshot({"count": 1}, 1)
        assert provider.read(context(session, "another-tenant")) == api.DataStoreSnapshot({}, 0)
        provider.write(context(session, "another-tenant"), None, 0)
        session.commit()
    with Session(engine) as session:
        assert provider.read(context(session, "another-tenant")).value is None
        assert provider.read(context(session)).value == {"count": 1}


@pytest.mark.parametrize("initial", [False, True])
def test_competing_writes_reject_stale_revisions(engine, initial):
    provider = DatabaseDataStoreProvider()
    if initial:
        with Session(engine) as session:
            provider.write(context(session), {"count": 0}, 0)
            session.commit()
    with Session(engine) as first, Session(engine) as second:
        a, b = provider.read(context(first)), provider.read(context(second))
        provider.write(context(first), {"winner": True}, a.version)
        first.commit()
        with pytest.raises(api.DataStoreConflictError) as failure:
            provider.write(context(second), {"winner": False}, b.version)
        assert map_bpmn_error(failure.value).status_code == 409
        assert map_bpmn_error(failure.value).error_code == "data_store_conflict"
        second.rollback()
    with Session(engine) as session:
        assert provider.read(context(session)).value == {"winner": True}


@pytest.mark.parametrize("use_connection", [False, True])
def test_caller_rollback_undoes_store_writes(engine, use_connection):
    provider = DatabaseDataStoreProvider()
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection if use_connection else engine) as session:
            provider.write(context(session), {"temporary": True}, 0)
            if use_connection:
                session.flush()
                transaction.rollback()
            else:
                session.rollback()
        if transaction.is_active:
            transaction.rollback()
    with Session(engine) as session:
        assert provider.read(context(session)).version == 0


def test_forward_migration_upgrade_and_downgrade(tmp_path):
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    path = Path(__file__).resolve().parents[4] / "migrations/versions/persistent_data_stores.py"
    spec = importlib.util.spec_from_file_location("persistent_data_stores", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        connection.execute(text("CREATE TABLE m8flow_tenant (id VARCHAR(255) PRIMARY KEY)"))
        module.upgrade()
        module.upgrade()
        connection.execute(text("SELECT document, version FROM m8flow_data_store"))
        module.downgrade()
    engine.dispose()
