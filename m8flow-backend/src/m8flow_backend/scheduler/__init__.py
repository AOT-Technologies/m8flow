# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import select

from m8flow_backend import workflow
from m8flow_backend.auth import install_postgres_rls_hook
from m8flow_backend.config import celery_worker_state_db
from m8flow_backend.db import session_scope
from m8flow_backend.models.m8flow_tenant import M8flowTenantModel, TenantStatus
from m8flow_backend.scheduler.celery_tenant import TenantAwareCelery, install_celery_tenant_signals
from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id


def _active_tenant_ids(session) -> list[str]:
    return list(
        session.scalars(
            select(M8flowTenantModel.id)
            .where(M8flowTenantModel.status == TenantStatus.ACTIVE)
            .order_by(M8flowTenantModel.id)
        ).all()
    )


def poll_due_jobs(*, limit: int = 100, worker_id: str | None = None) -> int:
    """Run due scheduler jobs per active tenant.

    Beat has no HTTP tenant. Passing ``tenant_id=None`` into ``workflow.run_due``
    mixes tenants on SQLite and sees no rows under PostgreSQL RLS. Bind each
    active tenant into the ContextVar (so ``SET LOCAL`` matches request-time
    RLS) and pass that id into core.
    """
    worker = worker_id or os.environ.get("M8FLOW_SCHEDULER_WORKER_ID") or "celery"
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        tenant_ids = _active_tenant_ids(session)

    processed = 0
    remaining = limit
    for tenant_id in tenant_ids:
        if remaining <= 0:
            break
        token = set_context_tenant_id(tenant_id)
        try:
            with session_scope() as session:
                processed += workflow.run_due(
                    session,
                    now=now,
                    limit=remaining,
                    worker_id=worker,
                    tenant_id=tenant_id,
                )
            remaining = limit - processed
        finally:
            reset_context_tenant_id(token)
    return processed


def create_celery_app():
    app = TenantAwareCelery("m8flow_backend")
    # Worker, Flower and the monitoring page may read this before (or without)
    # apply_m8flow_env_mapping(), so the documented M8FLOW_BACKEND_* names come first.
    broker = (
        os.environ.get("M8FLOW_BACKEND_CELERY_BROKER_URL")
        or os.environ.get("M8FLOW_CELERY_BROKER_URL")
        or os.environ.get("SPIFFWORKFLOW_BACKEND_CELERY_BROKER_URL")
        or "redis://localhost:6379/0"
    )
    app.conf.broker_url = broker
    app.conf.result_backend = os.environ.get("M8FLOW_BACKEND_CELERY_RESULT_BACKEND") or broker
    app.conf.beat_schedule = {
        "m8flow-run-due": {
            "task": "m8flow_backend.scheduler.poll_due_task",
            "schedule": float(os.environ.get("M8FLOW_SCHEDULER_POLL_SECONDS") or 10),
        }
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
