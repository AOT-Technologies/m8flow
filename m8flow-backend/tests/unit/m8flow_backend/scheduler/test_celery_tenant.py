# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import subprocess
import sys
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from celery import Celery

from m8flow_backend.identity import ensure_tenant
from m8flow_backend.models.m8flow_tenant import TenantStatus
from m8flow_backend.scheduler import poll_due_jobs
from m8flow_backend.scheduler.celery_tenant import (
    TenantAwareCelery,
    bind_celery_task_tenant,
    clear_celery_task_tenant,
)
from m8flow_backend.auth.tenant_context import (
    TENANT_SELECTION_HEADER_NAME,
    get_context_tenant_id,
    reset_context_tenant_id,
    set_context_tenant_id,
)


def test_send_task_injects_header_from_context(monkeypatch):
    captured: dict[str, object] = {}

    def fake_send(self, name, args=None, kwargs=None, **options):
        captured["name"] = name
        captured["headers"] = options.get("headers")
        return "ok"

    monkeypatch.setattr(Celery, "send_task", fake_send)
    app = TenantAwareCelery("m8flow-test")
    token = set_context_tenant_id("tenant-a")
    try:
        result = app.send_task("demo.task")
    finally:
        reset_context_tenant_id(token)

    assert result == "ok"
    assert captured["name"] == "demo.task"
    assert captured["headers"][TENANT_SELECTION_HEADER_NAME] == "tenant-a"


def test_send_task_skips_header_when_tenant_missing(monkeypatch):
    captured: dict[str, object] = {}

    def fake_send(self, name, args=None, kwargs=None, **options):
        captured["headers"] = options.get("headers")
        return "ok"

    monkeypatch.setattr(Celery, "send_task", fake_send)
    app = TenantAwareCelery("m8flow-test")
    app.send_task("demo.task")
    assert captured["headers"] is None


def test_send_task_does_not_overwrite_existing_header(monkeypatch):
    captured: dict[str, object] = {}

    def fake_send(self, name, args=None, kwargs=None, **options):
        captured["headers"] = options.get("headers")
        return "ok"

    monkeypatch.setattr(Celery, "send_task", fake_send)
    app = TenantAwareCelery("m8flow-test")
    token = set_context_tenant_id("from-context")
    try:
        app.send_task("demo.task", headers={TENANT_SELECTION_HEADER_NAME: "already"})
    finally:
        reset_context_tenant_id(token)

    assert captured["headers"][TENANT_SELECTION_HEADER_NAME] == "already"


def test_prerun_restores_context_from_header_and_postrun_clears():
    task = SimpleNamespace(
        request=SimpleNamespace(headers={TENANT_SELECTION_HEADER_NAME: "t9"})
    )
    bind_celery_task_tenant(task_id="abc", task=task)
    try:
        assert get_context_tenant_id() == "t9"
    finally:
        clear_celery_task_tenant(task_id="abc")
    assert get_context_tenant_id() is None


def test_prerun_ignores_task_without_tenant_header():
    task = SimpleNamespace(request=SimpleNamespace(headers={}))
    bind_celery_task_tenant(task_id="none", task=task)
    try:
        assert get_context_tenant_id() is None
    finally:
        clear_celery_task_tenant(task_id="none")


def test_poll_due_jobs_runs_per_active_tenant_never_none(monkeypatch, db_session):
    ensure_tenant(db_session, tenant_id="t-b", slug="t-b")
    ensure_tenant(db_session, tenant_id="t-a", slug="t-a")
    inactive = ensure_tenant(db_session, tenant_id="t-dead", slug="t-dead")
    inactive.status = TenantStatus.INACTIVE
    db_session.commit()

    calls: list[tuple[str | None, str | None]] = []

    def fake_run_due(session, **kwargs):
        calls.append((kwargs.get("tenant_id"), get_context_tenant_id()))
        return 0

    monkeypatch.setattr("m8flow_backend.workflow._run_due_bounded", fake_run_due)
    processed = poll_due_jobs(limit=100, worker_id="test-worker")

    assert processed == 0
    assert calls == [("t-a", "t-a"), ("t-b", "t-b")]
    assert all(tenant_id is not None for tenant_id, _ in calls)


def test_poll_due_jobs_with_no_tenants_does_not_call_run_due(monkeypatch, db_session):
    called = []

    def fake_run_due(session, **kwargs):
        called.append(kwargs)
        return 1

    monkeypatch.setattr("m8flow_backend.workflow._run_due_bounded", fake_run_due)
    assert poll_due_jobs() == 0
    assert called == []


def test_poll_due_jobs_rotates_first_tenant_and_wraps_after_deactivation(monkeypatch, db_session):
    first = ensure_tenant(db_session, tenant_id="t1", slug="t1")
    second = ensure_tenant(db_session, tenant_id="t2", slug="t2")
    ensure_tenant(db_session, tenant_id="t3", slug="t3")
    db_session.commit()
    called = []

    def fake_run_due(session, *, tenant_id, limit, **kwargs):
        called.append(tenant_id)
        return limit

    monkeypatch.setattr("m8flow_backend.workflow._run_due_bounded", fake_run_due)
    assert poll_due_jobs(limit=2, worker_id="worker-one") == 2
    first.status = TenantStatus.INACTIVE
    db_session.commit()
    assert poll_due_jobs(limit=2, worker_id="worker-two") == 2
    assert poll_due_jobs(limit=2, worker_id="worker-one") == 2
    assert poll_due_jobs(limit=2, worker_id="worker-two") == 2
    second.status = TenantStatus.INACTIVE
    db_session.commit()
    assert poll_due_jobs(limit=2) == 2
    assert called == ["t1", "t2", "t3", "t2", "t3"]


def test_poll_due_jobs_shares_remaining_limit_across_tenants(monkeypatch, db_session):
    ensure_tenant(db_session, tenant_id="t1", slug="t1")
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    ensure_tenant(db_session, tenant_id="t3", slug="t3")
    db_session.commit()

    seen_limits: list[int] = []

    def fake_run_due(session, **kwargs):
        seen_limits.append(kwargs["limit"])
        tenant_id = kwargs["tenant_id"]
        if tenant_id == "t1":
            return 80
        if tenant_id == "t2":
            return 20
        return 1

    monkeypatch.setattr("m8flow_backend.workflow._run_due_bounded", fake_run_due)
    assert poll_due_jobs(limit=100, worker_id="test-worker") == 100
    assert seen_limits == [100, 20]


@pytest.mark.parametrize("limit,first_count,expected_limits", [(1, 1, [2, 1]), (3, 2, [3, 1])])
def test_poll_due_jobs_does_not_expand_last_tenant_budget(
    monkeypatch, db_session, limit, first_count, expected_limits,
):
    for tenant_id in ("t1", "t2", "t3"):
        ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    db_session.commit()
    seen_limits = []

    def fake_run_due(session, **kwargs):
        seen_limits.append(kwargs["limit"])
        assert kwargs["queue_limit"] == (1 if limit == 1 else None)
        return first_count if kwargs["tenant_id"] == "t1" else 1

    monkeypatch.setattr("m8flow_backend.workflow._run_due_bounded", fake_run_due)
    assert poll_due_jobs(limit=limit) == max(2, limit)
    assert seen_limits == expected_limits


def test_worker_process_installs_postgres_rls_hook():
    """The Celery worker never calls ``create_app()``. Without the after_begin
    hook, the tenant ``poll_due_jobs`` and task headers bind never becomes
    ``app.current_tenant``, so RLS hides every tenant row from the worker and
    rejects its writes. A fresh interpreter, because this test process already
    registered the hook through ``create_app()``."""
    probe = (
        "import m8flow_backend.scheduler\n"
        "from sqlalchemy import event\n"
        "from sqlalchemy.orm import Session\n"
        "from m8flow_backend.auth.bind import _on_session_after_begin\n"
        "assert event.contains(Session, 'after_begin', _on_session_after_begin)\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[4] / "src")
    subprocess.run([sys.executable, "-c", probe], check=True, env=env)


def test_worker_process_installs_the_connector_registry():
    """Without ``create_app()``, core's default registry has no connectors, so
    the worker's service tasks and fact source polls could not reach the proxy."""
    probe = (
        "import m8flow_backend.scheduler\n"
        "from m8flow_core.services import service_tasks\n"
        "from m8flow_backend.secrets import build_host_service_task_registry\n"
        "assert service_tasks._DEFAULT_SERVICE_TASK_REGISTRY_FACTORY is build_host_service_task_registry\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[4] / "src")
    subprocess.run([sys.executable, "-c", probe], check=True, env=env)


def test_worker_state_db_reaches_the_celery_config(monkeypatch):
    """Set as config, not --statedb, so the worker reports it through inspect conf."""
    from m8flow_backend.scheduler import create_celery_app

    monkeypatch.delenv("M8FLOW_BACKEND_CELERY_WORKER_STATE_DB", raising=False)
    assert create_celery_app().conf.worker_state_db is None
    monkeypatch.setenv("M8FLOW_BACKEND_CELERY_WORKER_STATE_DB", "/var/lib/m8flow/celery/worker.state")
    app = create_celery_app()
    assert app.conf.worker_state_db == "/var/lib/m8flow/celery/worker.state"
    assert app.conf.table(with_defaults=False)["worker_state_db"] == "/var/lib/m8flow/celery/worker.state"


def test_beat_schedules_due_timer_poll_at_configured_interval(monkeypatch):
    from m8flow_backend.scheduler import create_celery_app

    monkeypatch.setenv("M8FLOW_SCHEDULER_POLL_SECONDS", "3")
    app = create_celery_app()

    schedule = app.conf.beat_schedule["m8flow-run-due"]
    assert schedule["task"] == "m8flow_backend.scheduler.poll_due_task"
    assert schedule["schedule"] == 3.0
