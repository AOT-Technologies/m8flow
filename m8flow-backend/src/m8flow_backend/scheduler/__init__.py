# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import os
import logging
from hashlib import sha256
from bisect import bisect_right
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from m8flow_backend import identity, workflow
from m8flow_backend.auth import install_postgres_rls_hook
from m8flow_backend.config import celery_worker_state_db
from m8flow_backend.db import session_scope
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus
from m8flow_backend.models.native import ConfigurationModel
from m8flow_backend.scheduler.celery_tenant import TenantAwareCelery, install_celery_tenant_signals
from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id


_POLL_CURSOR_KEY = "scheduler.last_poll_start_tenant"


def _active_tenant_ids(session: Session) -> list[str]:
    return sorted(
        session.scalars(
            select(M8flowTenantModel.id)
            .where(M8flowTenantModel.status == TenantStatus.ACTIVE)
        )
    )


def _reserve_tenant_order(session: Session) -> list[str]:
    # An upsert takes the same write lock on the cursor for every worker, even
    # when the first two polls start together and the row doesn't exist yet.
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else postgresql_insert
    last_first = session.execute(
        insert(ConfigurationModel)
        .values(key=_POLL_CURSOR_KEY, value="")
        .on_conflict_do_update(index_elements=[ConfigurationModel.key], set_={"value": ConfigurationModel.value})
        .returning(ConfigurationModel.value)
    ).scalar_one()
    tenant_ids = _active_tenant_ids(session)
    if not tenant_ids:
        return []

    start = bisect_right(tenant_ids, last_first) % len(tenant_ids)
    session.execute(
        update(ConfigurationModel)
        .where(ConfigurationModel.key == _POLL_CURSOR_KEY)
        .values(value=tenant_ids[start])
    )
    return tenant_ids[start:] + tenant_ids[:start]


def poll_due_jobs(*, limit: int = 100, worker_id: str | None = None) -> int:
    """Run due scheduler jobs per active tenant.

    A positive limit of one allows one item from each queue, at most two total.
    The expanded budget is shared across tenants, never expanded per tenant.
    Each poll rotates the first tenant before any workflow work begins.

    Beat has no HTTP tenant. Passing ``tenant_id=None`` into the workflow poller
    mixes tenants on SQLite and sees no rows under PostgreSQL RLS. Bind each
    active tenant into the ContextVar (so ``SET LOCAL`` matches request-time
    RLS) and pass that id into core.
    """
    if limit <= 0:
        return 0
    budget = max(2, limit)
    worker = worker_id or os.environ.get("M8FLOW_SCHEDULER_WORKER_ID") or "celery"
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        tenant_ids = _reserve_tenant_order(session)

    processed = 0
    remaining = budget
    for tenant_id in tenant_ids:
        if remaining <= 0:
            break
        token = set_context_tenant_id(tenant_id)
        try:
            with session_scope() as session:
                processed += workflow._run_due_bounded(
                    session,
                    now=now,
                    limit=remaining,
                    worker_id=worker,
                    tenant_id=tenant_id,
                    queue_limit=1 if limit == 1 else None,
                )
            remaining = budget - processed
        finally:
            reset_context_tenant_id(token)
    return processed


def poll_signal_deliveries(*, limit: int = 100) -> int:
    """Drain a bounded batch for each active tenant in its own transaction."""
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        tenant_ids = _active_tenant_ids(session)
    processed = 0
    for tenant_id in tenant_ids:
        token = set_context_tenant_id(tenant_id)
        try:
            with session_scope() as session:
                processed += workflow.run_signal_jobs(session, tenant_id=tenant_id, now=now, limit=limit)
        finally:
            reset_context_tenant_id(token)
    return processed


def _reserve_task_owner_batch(session: Session, tenant_id: str, limit: int) -> list[int]:
    from m8flow_core.models.work_item import WorkItemModel

    key = "scheduler.task_owner_cursor." + sha256(tenant_id.encode()).hexdigest()
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else postgresql_insert
    cursor = int(session.scalar(
        insert(ConfigurationModel).values(key=key, value="0")
        .on_conflict_do_update(index_elements=[ConfigurationModel.key], set_={"value": ConfigurationModel.value})
        .returning(ConfigurationModel.value)
    ) or 0)
    stmt = select(WorkItemModel.actual_owner_id).where(
        WorkItemModel.m8f_tenant_id == tenant_id,
        WorkItemModel.completed.is_(False),
        WorkItemModel.actual_owner_id.is_not(None),
    ).distinct().order_by(WorkItemModel.actual_owner_id)
    owner_ids = list(session.scalars(stmt.where(WorkItemModel.actual_owner_id > cursor).limit(limit)))
    if len(owner_ids) < limit:
        owner_ids.extend(session.scalars(
            stmt.where(WorkItemModel.actual_owner_id <= cursor).limit(limit - len(owner_ids))
        ))
    session.execute(update(ConfigurationModel).where(ConfigurationModel.key == key).values(
        value=str(owner_ids[-1] if owner_ids else 0)
    ))
    return owner_ids


def reconcile_task_owners(*, limit: int = 100) -> int:
    """Refresh a bounded batch of open-task owners per tenant."""
    from m8flow_core.models.user import UserModel
    from m8flow_backend.integrations.auth import get_auth_provider
    from m8flow_backend.integrations.auth.base.errors import AuthProviderError, UserNotFound
    from m8flow_backend.authorization import actor_is_super_admin

    if limit <= 0:
        return 0
    with session_scope() as session:
        tenant_ids = _active_tenant_ids(session)
    released = 0
    for tenant_id in tenant_ids:
        token = set_context_tenant_id(tenant_id)
        try:
            with session_scope() as session:
                tenant = session.get(M8flowTenantModel, tenant_id)
                if tenant is None or not tenant.directory_managed_lanes:
                    continue
                owner_ids = _reserve_task_owner_batch(session, tenant_id, limit)
            for owner_id in owner_ids:
                try:
                    with session_scope() as session:
                        user = session.get(UserModel, owner_id)
                        tenant = session.get(M8flowTenantModel, tenant_id)
                        if user is None or tenant is None:
                            continue
                        if actor_is_super_admin(user):
                            # A platform account can intentionally own a task after
                            # takeover without belonging to the selected organization.
                            try:
                                member = get_auth_provider().get_user_by_issuer_claim(
                                    username=user.username, issuer_claim=user.service,
                                )
                            except UserNotFound:
                                reason = "owner_removed"
                            else:
                                if member.subject != user.service_id:
                                    continue
                                if member.enabled:
                                    continue
                                reason = "owner_inactive"
                        else:
                            reason = identity.refresh_directory_task_memberships(session, user=user, tenant=tenant)
                        released += workflow.reconcile_task_owners_for_user(
                            session, tenant_id=tenant_id, user_id=user.id, reason=reason,
                        )
                except AuthProviderError:
                    logging.getLogger(__name__).warning(
                        "Task owner directory reconciliation unavailable for tenant %s", tenant_id,
                        exc_info=True,
                    )
        finally:
            reset_context_tenant_id(token)
    return released


def create_celery_app():
    app = TenantAwareCelery("m8flow_backend")
    broker = (
        os.environ.get("M8FLOW_BACKEND_CELERY_BROKER_URL")
        or os.environ.get("M8FLOW_CELERY_BROKER_URL")
        or "redis://localhost:6379/0"
    )
    app.conf.broker_url = broker
    app.conf.result_backend = os.environ.get("M8FLOW_BACKEND_CELERY_RESULT_BACKEND") or broker
    poll_seconds = float(os.environ.get("M8FLOW_SCHEDULER_POLL_SECONDS") or 10)
    app.conf.beat_schedule = {
        "m8flow-run-due": {
            "task": "m8flow_backend.scheduler.poll_due_task",
            "schedule": poll_seconds,
        },
        "m8flow-reconcile-task-owners": {
            "task": "m8flow_backend.scheduler.reconcile_task_owners_task",
            "schedule": 60.0,
        },
    }
    # Set as config rather than --statedb so the worker reports it through inspect conf,
    # which is how the Celery page knows whether that worker's revokes survive a restart.
    if state_db := celery_worker_state_db():
        app.conf.worker_state_db = state_db
    install_celery_tenant_signals()
    from m8flow_backend.services.celery_monitoring_service import install_celery_worker_commands
    from m8flow_backend.services.celery_task_history_service import install_celery_task_history_signals

    install_celery_task_history_signals()
    install_celery_worker_commands()
    # The worker never runs create_app(); without this the tenant bound above
    # and in poll_due_jobs never becomes app.current_tenant under RLS.
    install_postgres_rls_hook()
    # Nor the connector registry: without it every service task and fact
    # source poll the worker runs finds no connectors.
    from m8flow_backend.connectors.proxy_auth import install_connector_proxy_client_auth
    from m8flow_backend.secrets import install_registry_at_boot
    from m8flow_backend.workflow.service_task_params import install_service_task_literal_fallback

    install_connector_proxy_client_auth()
    install_registry_at_boot()
    install_service_task_literal_fallback()
    return app


celery_app = create_celery_app()


@celery_app.task(name="m8flow_backend.scheduler.poll_due_task")
def poll_due_task() -> int:
    return poll_due_jobs()


@celery_app.task(name="m8flow_backend.scheduler.poll_signal_deliveries_task")
def poll_signal_deliveries_task() -> int:
    # Keep the previous task name available for already queued Celery messages.
    return poll_signal_deliveries()



@celery_app.task(name="m8flow_backend.scheduler.reconcile_task_owners_task")
def reconcile_task_owners_task() -> int:
    return reconcile_task_owners()
