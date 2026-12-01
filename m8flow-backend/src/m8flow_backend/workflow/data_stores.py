"""SQLAlchemy persistence for the core's public BPMN Data Store hook."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from m8flow_core import api
from m8flow_backend.models.data_store import DataStoreModel


class DatabaseDataStoreProvider:
    def read(self, context: api.DataStoreContext) -> api.DataStoreSnapshot:
        row = context.session.execute(
            select(DataStoreModel.document, DataStoreModel.version).where(
                DataStoreModel.m8f_tenant_id == context.tenant_id,
                DataStoreModel.store_key == context.store_key,
            )
        ).first()
        return api.DataStoreSnapshot(row.document, row.version) if row else api.DataStoreSnapshot({}, 0)

    def write(
        self, context: api.DataStoreContext, value: Any, expected_version: int,
    ) -> api.DataStoreSnapshot:
        now = datetime.now(UTC)
        table = DataStoreModel.__table__
        if expected_version == 0:
            dialect = context.session.get_bind().dialect.name
            insert = pg_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
            if insert is None:
                raise api.DataStoreExecutionError("Persistent Data Stores require PostgreSQL or SQLite")
            statement = insert(table).values(
                m8f_tenant_id=context.tenant_id, store_key=context.store_key,
                document=value, version=1, created_at=now, updated_at=now,
            ).on_conflict_do_nothing(index_elements=[table.c.m8f_tenant_id, table.c.store_key])
        else:
            statement = update(table).where(
                table.c.m8f_tenant_id == context.tenant_id,
                table.c.store_key == context.store_key,
                table.c.version == expected_version,
            ).values(document=value, version=expected_version + 1, updated_at=now)
        version = context.session.execute(statement.returning(table.c.version)).scalar_one_or_none()
        if version is None:
            raise api.DataStoreConflictError(
                f"Data Store {context.store_key!r} changed after this task read it. Retry the failed task."
            )
        return api.DataStoreSnapshot(value, version)


def install_data_store_provider() -> None:
    # Older core releases remain importable while the coordinated release is
    # prepared. Catalog validation rejects stores until the public hook exists.
    register = getattr(api, "set_default_data_store_provider_factory", None)
    if register is not None:
        register(DatabaseDataStoreProvider)
