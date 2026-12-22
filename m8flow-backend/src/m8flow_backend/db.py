# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, ForeignKeyConstraint, MetaData, and_, create_engine, func, or_
from sqlalchemy.orm import Session, sessionmaker

from m8flow_core.models.base import Base as CoreBase
from m8flow_backend.models.host_base import HostBase

LOGGER = logging.getLogger(__name__)

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def database_url() -> str:
    return (
        os.environ.get("M8FLOW_BACKEND_DATABASE_URI")
        or os.environ.get("M8FLOW_DATABASE_URI")
        or "sqlite:///:memory:"
    )


def _sqlalchemy_echo_enabled() -> bool:
    return (os.environ.get("M8FLOW_SQLALCHEMY_ECHO") or "").strip().lower() in {"1", "true", "yes", "on"}


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = database_url()
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        _engine = create_engine(
            url, echo=_sqlalchemy_echo_enabled(), future=True, connect_args=connect_args
        )
        from m8flow_backend.observability.sql_timing import attach_sql_timing_listeners

        attach_sql_timing_listeners(_engine)
        assert_disjoint_table_names()
    return _engine


def current_session() -> Session:
    """The session for the current execution, cached on `g`.

    Cached per *app* context, not just per request: services are written against
    a stable `db.session` for the whole call (query a row, commit, then refresh
    or mutate it). Background callers -- the NATS consumer and notification
    worker, celery jobs, scripts -- hold only an app context, and handing them a
    brand new session per access broke exactly that pattern ("Instance ... is
    not persistent within this Session"). `_close_app_context_session` in
    `app.py` closes whatever this created outside a request.
    """
    try:
        from flask import g, has_app_context

        if has_app_context():
            session = getattr(g, "db_session", None)
            if session is not None:
                return session
            session = get_session_factory()()
            g.db_session = session
            # Only a session this function opened may be closed on app-context teardown;
            # a caller that pinned its own session to `g` keeps ownership of it.
            g.m8flow_owns_db_session = True
            return session
    except RuntimeError:
        # Called outside any Flask app/request context (e.g. a script or
        # background job) - expected, fall through to a fresh session below.
        LOGGER.debug("current_session() called outside Flask app context; using a new session", exc_info=True)
    return get_session_factory()()


class _Db:
    or_ = staticmethod(or_)
    and_ = staticmethod(and_)
    func = func

    @property
    def session(self) -> Session:
        return current_session()

    @property
    def engine(self) -> Engine:
        return get_engine()


db = _Db()


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )
    return _session_factory


def reset_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def forget_engine_after_fork() -> None:
    """In a forked child (a Celery prefork pool process): drop the parent's pool without
    closing its sockets, which the parent still owns. SQLAlchemy's documented pattern."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose(close=False)
    _engine = None
    _session_factory = None


def alembic_target_metadata() -> list[MetaData]:
    """Both core and host metadatas, with every host model imported.

    Alembic autogenerate and ``create_all`` must see the full host surface,
    including models that live outside ``models/native.py``.
    """
    import m8flow_core.models  # noqa: F401
    import m8flow_backend.models  # noqa: F401
    import m8flow_backend.connectors.configuration  # noqa: F401

    return [CoreBase.metadata, HostBase.metadata]


_COMPENSATION_JOURNAL_TABLES = frozenset(
    {"compensation_scope", "compensation_run", "compensation_record"}
)
_LATER_CORE_TABLES = frozenset({"task_search_configuration", "task_search_variable"})


def combined_model_metadata(*, legacy_compensation_foreign_keys: bool = True) -> MetaData:
    """Return one metadata collection so cross-core/host foreign keys resolve.

    The host models reference tables owned by m8flow-core. SQLAlchemy cannot
    sort or create those host tables when each metadata collection is passed
    to ``create_all`` separately, even if the referenced core tables were
    created first in the database. Copying both collections into one metadata
    object lets SQLAlchemy resolve the cross-metadata foreign keys.

    The historical root migration calls this with no arguments and must keep
    producing the schema shape expected by the following historical migration,
    including its single-column compensation-journal FK. The current ORM's
    tenant-scoped composite FK is applied by the forward migration. Runtime
    ``create_all`` callers should pass ``legacy_compensation_foreign_keys=False``
    to use the post-migration tenant-scoped schema without a redundant
    single-column process-instance foreign key.
    """
    combined = MetaData()
    for metadata in alembic_target_metadata():
        for table in metadata.tables.values():
            # The forward host revision owns these tables, including their RLS policies.
            if legacy_compensation_foreign_keys and table.name in _LATER_CORE_TABLES:
                continue
            table.to_metadata(combined)
    if legacy_compensation_foreign_keys:
        _use_legacy_compensation_foreign_keys(combined)
    else:
        _use_tenant_scoped_compensation_foreign_keys(combined)
    return combined


def _use_legacy_compensation_foreign_keys(metadata: MetaData) -> None:
    """Project the journal tables onto the schema expected by old migrations.

    The root baseline is intentionally dynamic and imports this helper from
    the host package. Keep that baseline's output compatible with the
    historical compensation-journal revision; the forward revision then
    upgrades these references to the current tenant-scoped shape.
    """
    for table_name in _COMPENSATION_JOURNAL_TABLES:
        table = metadata.tables.get(table_name)
        if table is None:
            continue
        for constraint in tuple(table.foreign_key_constraints):
            elements = tuple(constraint.elements)
            if (
                {
                    (element.parent.name, element.target_fullname)
                    for element in elements
                }
                == {
                    ("m8f_tenant_id", "process_instance.m8f_tenant_id"),
                    ("process_instance_id", "process_instance.id"),
                }
            ):
                table.constraints.remove(constraint)
                for element in elements:
                    foreign_keys = table.c[element.parent.name].foreign_keys
                    for foreign_key in tuple(foreign_keys):
                        if foreign_key.target_fullname == element.target_fullname:
                            foreign_keys.discard(foreign_key)
                break
        if not any(
            tuple(element.parent.name for element in constraint.elements)
            == ("process_instance_id",)
            and tuple(element.target_fullname for element in constraint.elements)
            == ("process_instance.id",)
            for constraint in table.foreign_key_constraints
        ):
            table.append_constraint(
                ForeignKeyConstraint(["process_instance_id"], ["process_instance.id"])
            )


def _use_tenant_scoped_compensation_foreign_keys(metadata: MetaData) -> None:
    """Match the post-forward-migration journal schema used by runtime create_all."""
    for table_name in _COMPENSATION_JOURNAL_TABLES:
        table = metadata.tables.get(table_name)
        if table is None:
            continue
        has_tenant_scoped_reference = any(
            {
                (element.parent.name, element.target_fullname)
                for element in constraint.elements
            }
            == {
                ("m8f_tenant_id", "process_instance.m8f_tenant_id"),
                ("process_instance_id", "process_instance.id"),
            }
            for constraint in table.foreign_key_constraints
        )
        if not has_tenant_scoped_reference:
            continue
        for constraint in tuple(table.foreign_key_constraints):
            if (
                len(constraint.elements) == 1
                and constraint.elements[0].parent.name == "process_instance_id"
                and constraint.elements[0].target_fullname == "process_instance.id"
            ):
                table.constraints.remove(constraint)
                for foreign_key in tuple(table.c.process_instance_id.foreign_keys):
                    if foreign_key.target_fullname == "process_instance.id":
                        table.c.process_instance_id.foreign_keys.discard(foreign_key)


def assert_disjoint_table_names() -> None:
    alembic_target_metadata()

    overlap = set(CoreBase.metadata.tables) & set(HostBase.metadata.tables)
    if overlap:
        raise RuntimeError(f"Host Base remaps core tables: {sorted(overlap)}")


def create_all(engine: Engine | None = None) -> None:
    bind = engine or get_engine()
    assert_disjoint_table_names()
    combined_model_metadata(legacy_compensation_foreign_keys=False).create_all(bind)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def attach_host_timestamp_listeners() -> None:
    """Import host models so their compatibility listeners are registered.

    Timestamp listeners are attached to ``HostBase`` at declaration time,
    matching the core model behavior.  Keep this function for the application
    startup call and for downstream callers that used the old API.
    """
    import m8flow_backend.models  # noqa: F401
    import m8flow_backend.connectors.configuration  # noqa: F401
