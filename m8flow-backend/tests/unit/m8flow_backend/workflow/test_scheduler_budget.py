# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Queue fairness, capacity reuse and bounded remaining poll budgets."""

from datetime import datetime, timezone

import pytest

from m8flow_backend import workflow
from m8flow_backend.errors import ApiError


@pytest.mark.parametrize(
    "limit,jobs,signals,expected_jobs,expected_signals",
    [
        (1, 100, 100, 1, 1),
        (1, 100, 0, 1, 0),
        (1, 0, 100, 0, 1),
        (2, 100, 100, 1, 1),
        (5, 100, 100, 4, 1),
        (5, 100, 0, 5, 0),
        (5, 0, 100, 0, 5),
        (5, 1, 100, 1, 4),
        (5, 0, 0, 0, 0),
    ],
)
def test_poll_reserves_signal_capacity_and_reuses_idle_capacity(
    monkeypatch, db_session, limit, jobs, signals, expected_jobs, expected_signals,
):
    remaining = {"jobs": jobs, "signals": signals}
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(workflow, "_retire_stale_timer_starts", lambda *args: None)

    def run_jobs(session, **kwargs):
        assert kwargs["limit"] > 0
        assert kwargs["tenant_id"] == "busy-tenant"
        assert kwargs["now"] is now
        assert kwargs["worker_id"] == "budget-test"
        count = min(kwargs["limit"], remaining["jobs"])
        remaining["jobs"] -= count
        return count

    def run_signals(session, command):
        assert command.limit > 0
        assert command.tenant_id == "busy-tenant"
        assert command.now is now
        count = min(command.limit, remaining["signals"])
        remaining["signals"] -= count
        return [object() for _ in range(count)]

    monkeypatch.setattr(workflow.api, "run_due_scheduler_jobs", run_jobs)
    monkeypatch.setattr(workflow.api, "execute_command", run_signals)
    assert workflow.run_due(
        db_session, now=now, limit=limit, tenant_id="busy-tenant", worker_id="budget-test",
    ) == expected_jobs + expected_signals
    assert jobs - remaining["jobs"] == expected_jobs
    assert signals - remaining["signals"] == expected_signals


def test_scheduler_uses_the_same_resolver_for_both_batches(monkeypatch, db_session):
    calls = []
    resolver = object()
    monkeypatch.setattr(workflow, "_retire_stale_timer_starts", lambda *args: None)
    monkeypatch.setattr(workflow, "_call_activity_resolver", lambda session, *, record_resolved_releases: resolver)
    monkeypatch.setattr(workflow.api, "execute_command", lambda *args: [])

    def run_jobs(session, *, now, limit, worker_id, tenant_id, call_activity_resolver):
        calls.append((limit, call_activity_resolver))
        return limit

    monkeypatch.setattr(workflow.api, "run_due_scheduler_jobs", run_jobs)
    assert workflow.run_due(db_session, tenant_id="busy-tenant", limit=3) == 3
    assert calls == [(2, resolver), (1, resolver)]


@pytest.mark.parametrize("limit", [0, -1])
def test_invalid_limit_keeps_core_validation_and_host_error_mapping(monkeypatch, db_session, limit):
    monkeypatch.setattr(workflow, "_retire_stale_timer_starts", lambda *args: None)

    def unexpected_signal(*args):
        pytest.fail("An invalid limit must not poll signal deliveries")

    monkeypatch.setattr(workflow.api, "execute_command", unexpected_signal)
    with pytest.raises(ApiError, match="Scheduler job limit must be greater than zero"):
        workflow.run_due(db_session, tenant_id="busy-tenant", limit=limit)


@pytest.mark.parametrize("signals", [0, 1])
def test_last_remaining_slot_never_expands_the_aggregate_budget(monkeypatch, db_session, signals):
    monkeypatch.setattr(workflow, "_retire_stale_timer_starts", lambda *args: None)
    job_limits = []

    def run_jobs(session, **kwargs):
        job_limits.append(kwargs["limit"])
        return kwargs["limit"]

    monkeypatch.setattr(workflow.api, "run_due_scheduler_jobs", run_jobs)
    monkeypatch.setattr(workflow.api, "execute_command", lambda *args: [object()] * signals)
    assert workflow._run_due_bounded(db_session, tenant_id="busy-tenant", limit=1) == 1
    assert job_limits == ([] if signals else [1])


def test_poll_without_explicit_tenant_only_runs_scheduler(monkeypatch, db_session):
    limits = []

    def run_jobs(session, **kwargs):
        assert kwargs["tenant_id"] is None
        limits.append(kwargs["limit"])
        return kwargs["limit"]

    def unexpected_signal(*args):
        pytest.fail("Signal delivery requires an explicit tenant")

    monkeypatch.setattr(workflow.api, "run_due_scheduler_jobs", run_jobs)
    monkeypatch.setattr(workflow.api, "execute_command", unexpected_signal)
    assert workflow.run_due(db_session, limit=1) == 1
    assert limits == [1]
