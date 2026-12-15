# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Tenant-isolation and query tests for NatsEventAuditQueryService.

There is no ORM-level tenant auto-filter on this branch and PostgreSQL RLS does not run
under the SQLite unit engine, so **this service's explicit filter is the application-layer
tenant isolation for this table** and these tests are the safety net for it.

Tests cover:
- reads are constrained to one tenant unless all_tenants is asked for explicitly
- a missing tenant fails closed with 400 rather than returning everything
- another tenant's event is a 404, not a 403, so ids cannot be probed
- summary and per-tenant aggregation, including un-attributable rows
- filters, pagination, page-size cap, and rejection of unknown outcomes
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from m8flow_backend.db import get_session_factory
from m8flow_backend.errors import ApiError
from m8flow_backend.models import M8flowTenantModel
from m8flow_backend.models.nats_event_audit import (
    NatsEventAuditModel,
    NatsEventOutcome,
    NatsEventWorker,
)
from m8flow_backend.services.nats_event_audit_query_service import (
    MAX_PAGE_SIZE,
    NatsEventAuditQueryService as Q,
)

ACME = "tenant-acme"
GLOBEX = "tenant-globex"


@pytest.fixture
def app(db_engine):
    return db_engine


def _tenant(tenant_id: str, slug: str) -> None:
    with get_session_factory()() as session:
        session.add(M8flowTenantModel(id=tenant_id, name=slug.title(), slug=slug))
        session.commit()


def _row(**kwargs) -> NatsEventAuditModel:
    defaults = {
        "worker": NatsEventWorker.consumer.value,
        "outcome": NatsEventOutcome.instantiated.value,
        "completed_at_in_seconds": 1000,
    }
    if "tenant_id" in kwargs:
        kwargs["m8f_tenant_id"] = kwargs.pop("tenant_id")
    row = NatsEventAuditModel(**{**defaults, **kwargs})
    with get_session_factory()() as session:
        session.add(row)
        session.commit()
    return row


@pytest.fixture
def seeded(app):
    """Two tenants plus one un-attributable row."""
    _tenant(ACME, "acme")
    _tenant(GLOBEX, "globex")

    _row(tenant_id=ACME, event_id="acme-ok", process_identifier="g/p", username="alice")
    _row(
        tenant_id=ACME,
        event_id="acme-bad",
        outcome=NatsEventOutcome.rejected_auth.value,
        error_message="invalid api_key",
        process_identifier="g/p",
        username="bob",
    )
    _row(
        tenant_id=ACME,
        event_id="acme-queued",
        outcome=NatsEventOutcome.queued.value,
        completed_at_in_seconds=None,
    )
    _row(tenant_id=GLOBEX, event_id="globex-ok", username="carol")
    _row(
        tenant_id=None,
        event_id=None,
        outcome=NatsEventOutcome.invalid_payload.value,
        error_message="malformed subject",
    )
    return app


class TestTenantIsolation:
    def test_a_tenant_sees_only_its_own_events(self, seeded):
        result = Q.list_events(tenant_id=ACME)

        ids = {r["eventId"] for r in result["results"]}
        assert ids == {"acme-ok", "acme-bad", "acme-queued"}
        assert result["pagination"]["total"] == 3

    def test_another_tenants_events_are_not_reachable(self, seeded):
        result = Q.list_events(tenant_id=GLOBEX)

        assert {r["eventId"] for r in result["results"]} == {"globex-ok"}

    def test_all_tenants_returns_everything_including_unattributed(self, seeded):
        result = Q.list_events(tenant_id=None, all_tenants=True)

        assert result["pagination"]["total"] == 5
        assert any(r["tenantId"] is None for r in result["results"])

    def test_no_tenant_and_no_all_tenants_fails_closed(self, seeded):
        """The dangerous default: this must refuse, not return every tenant's rows."""
        with pytest.raises(ApiError) as exc:
            Q.list_events(tenant_id=None)

        assert exc.value.status_code == 400
        assert exc.value.error_code == "tenant_context_required"

    def test_summary_is_tenant_scoped(self, seeded):
        acme = Q.summary(tenant_id=ACME)
        globex = Q.summary(tenant_id=GLOBEX)

        assert acme["total"] == 3
        assert acme["instantiated"] == 1
        assert acme["failed"] == 1
        assert acme["queued"] == 1
        assert globex["total"] == 1

    def test_summary_fails_closed_without_a_tenant(self, seeded):
        with pytest.raises(ApiError) as exc:
            Q.summary(tenant_id=None)
        assert exc.value.status_code == 400


def _id(event_id: str | None) -> int:
    """The audit row id of a seeded event (rows without an event id match None)."""
    column = NatsEventAuditModel.event_id
    with get_session_factory()() as session:
        where = column.is_(None) if event_id is None else column == event_id
        return session.scalars(select(NatsEventAuditModel.id).where(where)).one()


class TestGetEvent:
    def test_returns_the_tenants_own_event(self, seeded):
        event = Q.get_event(_id("acme-ok"), tenant_id=ACME)

        assert event["eventId"] == "acme-ok"
        assert event["processIdentifier"] == "g/p"

    def test_another_tenants_event_is_a_404_not_a_403(self, seeded):
        """A 403 would confirm the id exists, which is a probing oracle."""
        with pytest.raises(ApiError) as exc:
            Q.get_event(_id("globex-ok"), tenant_id=ACME)

        assert exc.value.status_code == 404

    def test_an_unknown_event_is_the_same_404(self, seeded):
        with pytest.raises(ApiError) as exc:
            Q.get_event(999_999, tenant_id=ACME)

        assert exc.value.status_code == 404

    def test_a_super_admin_can_read_across_tenants(self, seeded):
        event = Q.get_event(_id("globex-ok"), tenant_id=None, all_tenants=True)

        assert event["tenantId"] == GLOBEX

    def test_finds_an_event_that_has_no_event_id(self, seeded):
        # Parse failures carry no event id, and they are the rows most worth inspecting.
        event = Q.get_event(_id(None), tenant_id=None, all_tenants=True)

        assert event["errorMessage"] == "malformed subject"


class TestFilters:
    def test_by_outcome(self, seeded):
        result = Q.list_events(tenant_id=ACME, outcome=NatsEventOutcome.rejected_auth.value)

        assert {r["eventId"] for r in result["results"]} == {"acme-bad"}

    def test_failures_only_excludes_success_and_queued(self, seeded):
        result = Q.list_events(tenant_id=ACME, failures_only=True)

        assert {r["eventId"] for r in result["results"]} == {"acme-bad"}

    def test_by_username_exact(self, seeded):
        result = Q.list_events(tenant_id=ACME, username="bob")

        assert {r["eventId"] for r in result["results"]} == {"acme-bad"}

    def test_by_username_is_a_contains_search(self, app):
        """A search box, not an exact-match field: typing part of a name must find it."""
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="e1", username="alice.smith")

        result = Q.list_events(tenant_id=ACME, username="smith")

        assert {r["eventId"] for r in result["results"]} == {"e1"}

    def test_by_username_is_case_insensitive(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="e1", username="Alice")

        result = Q.list_events(tenant_id=ACME, username="alice")

        assert {r["eventId"] for r in result["results"]} == {"e1"}

    def test_by_event_id_exact(self, seeded):
        result = Q.list_events(tenant_id=ACME, event_id="acme-ok")

        assert len(result["results"]) == 1

    def test_by_process_identifier_is_a_contains_search(self, app):
        """The bug this locks in: "group" must find "group-a/flow-a", not require the
        full identifier -- the UI ships this as a free-text search box, not a dropdown."""
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="e1", process_identifier="group-a/flow-a")
        _row(tenant_id=ACME, event_id="e2", process_identifier="other/proc")

        result = Q.list_events(tenant_id=ACME, process_identifier="group")

        assert {r["eventId"] for r in result["results"]} == {"e1"}

    def test_by_process_identifier_matches_a_middle_fragment(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="e1", process_identifier="group-a/flow-a")

        result = Q.list_events(tenant_id=ACME, process_identifier="a/flow")

        assert {r["eventId"] for r in result["results"]} == {"e1"}

    def test_by_event_id_is_also_a_contains_search(self, app):
        """Consistent with process/username: a fragment of the id should still find it."""
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="9b627319-f807-42e6-abd8-9fccc5ac13ef")

        result = Q.list_events(tenant_id=ACME, event_id="f807-42e6")

        assert len(result["results"]) == 1

    def test_an_unknown_outcome_is_rejected(self, seeded):
        with pytest.raises(ApiError) as exc:
            Q.list_events(tenant_id=ACME, outcome="not-a-real-outcome")

        assert exc.value.status_code == 400
        assert exc.value.error_code == "invalid_outcome"

    def test_date_range_filters_on_queued_time(self, app):
        """Filtering on completion would hide in-flight rows and make the backlog look
        empty, which is the opposite of useful."""
        _tenant(ACME, "acme")
        row = _row(
            tenant_id=ACME,
            event_id="in-flight",
            outcome=NatsEventOutcome.queued.value,
            completed_at_in_seconds=None,
        )
        queued_at = row.created_at_in_seconds

        assert Q.list_events(tenant_id=ACME, since_in_seconds=queued_at)["pagination"]["total"] == 1
        assert (
            Q.list_events(tenant_id=ACME, since_in_seconds=queued_at + 10)["pagination"]["total"]
            == 0
        )


class TestPagination:
    def test_pages_results_and_reports_totals(self, app):
        _tenant(ACME, "acme")
        for i in range(7):
            _row(tenant_id=ACME, event_id=f"e{i}")

        page1 = Q.list_events(tenant_id=ACME, page=1, per_page=3)
        page3 = Q.list_events(tenant_id=ACME, page=3, per_page=3)

        assert len(page1["results"]) == 3
        assert len(page3["results"]) == 1
        assert page1["pagination"]["total"] == 7
        assert page1["pagination"]["pages"] == 3

    def test_per_page_is_capped(self, seeded):
        result = Q.list_events(tenant_id=ACME, per_page=100_000)

        assert result["pagination"]["perPage"] == MAX_PAGE_SIZE

    def test_newest_first(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="older")
        _row(tenant_id=ACME, event_id="newer")

        result = Q.list_events(tenant_id=ACME)

        assert result["results"][0]["eventId"] == "newer"


class TestSummaryCounts:
    def test_counts_suppressed_duplicate_deliveries(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="a", duplicate_count=3)
        _row(tenant_id=ACME, event_id="b", duplicate_count=2)

        assert Q.summary(tenant_id=ACME)["duplicateDeliveries"] == 5

    def test_duplicate_total_is_zero_not_none_when_there_are_none(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="a")

        assert Q.summary(tenant_id=ACME)["duplicateDeliveries"] == 0


class TestPerTenant:
    def test_groups_counts_by_tenant_and_resolves_slugs(self, seeded):
        rows = {entry["tenantId"]: entry for entry in Q.per_tenant()}

        assert rows[ACME]["tenantSlug"] == "acme"
        assert rows[ACME]["queued"] == 1
        assert rows[ACME]["instantiated"] == 1
        assert rows[ACME]["failed"] == 1
        assert rows[ACME]["total"] == 3
        assert rows[GLOBEX]["tenantSlug"] == "globex"

    def test_surfaces_unattributable_rows_rather_than_dropping_them(self, seeded):
        rows = {entry["tenantId"]: entry for entry in Q.per_tenant()}

        assert None in rows, "a malformed-subject row must still be visible somewhere"
        assert rows[None]["tenantSlug"] == "(unattributed)"
        assert rows[None]["failed"] == 1

    def test_orders_worst_backlog_first(self, app):
        _tenant(ACME, "acme")
        _tenant(GLOBEX, "globex")
        _row(tenant_id=GLOBEX, event_id="g1", outcome=NatsEventOutcome.queued.value)
        _row(tenant_id=GLOBEX, event_id="g2", outcome=NatsEventOutcome.queued.value)
        _row(tenant_id=ACME, event_id="a1", outcome=NatsEventOutcome.queued.value)

        assert [e["tenantId"] for e in Q.per_tenant()] == [GLOBEX, ACME]

    def test_reports_last_activity(self, seeded):
        rows = {entry["tenantId"]: entry for entry in Q.per_tenant()}

        assert rows[ACME]["lastActivityInSeconds"] > 0


class TestStreamIdentification:
    def test_each_event_names_the_stream_it_came_from(self, seeded, monkeypatch):
        from m8flow_backend.services import nats_event_audit_query_service as module

        monkeypatch.setattr(module, "nats_events_stream_name", lambda: "EVENTS_X")
        monkeypatch.setattr(module, "nats_notifications_stream_name", lambda: "NOTIFY_X")
        _row(tenant_id=ACME, event_id="acme-mail", worker=NatsEventWorker.notification_worker.value)

        streams = {
            e["eventId"]: e["streamName"]
            for e in Q.list_events(tenant_id=ACME, all_tenants=False)["results"]
        }

        assert streams["acme-ok"] == "EVENTS_X"
        assert streams["acme-mail"] == "NOTIFY_X"

    def test_worker_filter_selects_one_stream(self, seeded):
        _row(tenant_id=ACME, event_id="acme-mail", worker=NatsEventWorker.notification_worker.value)

        results = Q.list_events(
            tenant_id=ACME, all_tenants=False, worker=NatsEventWorker.notification_worker.value
        )["results"]

        assert [e["eventId"] for e in results] == ["acme-mail"]


class TestCountsCoverTriggerEventsOnly:
    """A sent email is not a started process instance, and a failed one is not a trigger
    event that never started one."""

    @pytest.fixture
    def with_notifications(self, seeded):
        for outcome in (NatsEventOutcome.instantiated.value, NatsEventOutcome.transient_error.value):
            _row(
                tenant_id=ACME,
                event_id=f"email-{outcome}",
                worker=NatsEventWorker.notification_worker.value,
                outcome=outcome,
            )
        return seeded

    def test_summary(self, with_notifications):
        acme = Q.summary(tenant_id=ACME)

        assert (acme["total"], acme["instantiated"], acme["failed"]) == (3, 1, 1)

    def test_per_tenant(self, with_notifications):
        acme = {entry["tenantId"]: entry for entry in Q.per_tenant()}[ACME]

        assert (acme["total"], acme["instantiated"], acme["failed"]) == (3, 1, 1)
        # email events are counted, but apart from the trigger counts.
        assert (acme["emailsSent"], acme["emailFailures"]) == (1, 1)

    def test_a_tenant_with_only_email_events_is_listed(self, app):
        _tenant(ACME, "acme")
        _row(tenant_id=ACME, event_id="email-only", worker=NatsEventWorker.notification_worker.value)

        [acme] = Q.per_tenant()

        assert (acme["tenantSlug"], acme["total"], acme["emailsSent"], acme["emailFailures"]) == ("acme", 0, 1, 0)


class TestUnattributedRowsWrittenByTheService:
    def test_read_back_without_a_tenant_alongside_older_null_rows(self, app):
        from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

        _row(tenant_id=None, event_id=None, outcome=NatsEventOutcome.invalid_payload.value)
        NatsEventAuditService.record_outcome(
            tenant_id=None, event_id=None, outcome=NatsEventOutcome.invalid_payload.value
        )

        [entry] = Q.per_tenant()
        assert (entry["tenantId"], entry["tenantSlug"], entry["failed"]) == (None, "(unattributed)", 2)
        events = Q.list_events(tenant_id=None, all_tenants=True)["results"]
        assert [event["tenantId"] for event in events] == [None, None]
