"""Tenant resolution for the notification worker's SMTP lookup.

The worker runs outside any request context and sets the active tenant in the
ContextVar (`set_context_tenant_id`), so a `g`-only read of the tenant id found
nothing and every send reported `skipped:smtp_unconfigured` -- the tenant's
NATS_SMTP_* secrets were configured and still never used. These tests pin the
`get_tenant_id()` resolution, exercising both the worker's non-request shape and
the request shape a route provides.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from flask import g

from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id
from m8flow_backend.secrets import add_secret
from m8flow_backend.services.external_form_notification_service import (
    ExternalFormNotificationService,
)
from m8flow_backend.services import external_form_notification_service as notification_service

TENANT = "t1"


@pytest.fixture
def _tenant_smtp_secrets(db_session):
    from m8flow_backend.identity import ensure_user

    user = ensure_user(
        db_session,
        username="alice",
        service="https://example.test/realms/m8flow",
        service_id="alice",
    )
    for key, value in (
        ("NATS_SMTP_HOST", "smtp.example.test"),
        ("NATS_SMTP_FROM_EMAIL", "noreply@example.test"),
        ("NATS_SMTP_PORT", "2525"),
        ("NATS_SMTP_STARTTLS", "true"),
    ):
        add_secret(db_session, tenant_id=TENANT, key=key, value=value, user_id=user.id)
    db_session.commit()
    return user


def test_resolve_smtp_settings_uses_the_context_tenant_outside_a_request(
    app, _tenant_smtp_secrets
):
    """The worker's shape: app context only, tenant in the ContextVar."""
    with app.app_context():
        token = set_context_tenant_id(TENANT)
        try:
            settings = ExternalFormNotificationService.resolve_smtp_settings()
        finally:
            reset_context_tenant_id(token)

    assert settings is not None
    assert settings["host"] == "smtp.example.test"
    assert settings["from_email"] == "noreply@example.test"
    assert settings["port"] == 2525
    assert settings["starttls"] is True


def test_resolve_smtp_settings_still_uses_the_request_tenant(app, db_session, _tenant_smtp_secrets):
    with app.test_request_context("/"):
        g.db_session = db_session
        g.m8flow_tenant_id = TENANT
        settings = ExternalFormNotificationService.resolve_smtp_settings()

    assert settings is not None
    assert settings["host"] == "smtp.example.test"


def test_resolve_smtp_settings_is_none_without_an_active_tenant(app, _tenant_smtp_secrets):
    """No tenant at all must read as "not configured", never raise."""
    with app.app_context():
        assert ExternalFormNotificationService.resolve_smtp_settings() is None


def test_resolve_smtp_settings_is_none_for_a_tenant_without_secrets(app, _tenant_smtp_secrets):
    with app.app_context():
        token = set_context_tenant_id("other-tenant")
        try:
            assert ExternalFormNotificationService.resolve_smtp_settings() is None
        finally:
            reset_context_tenant_id(token)


# ---------------------------------------------------------------------------
# Parking lifecycle: a tenant with no usable SMTP config must not be retried
# forever, and must recover by itself once the secrets appear.
# ---------------------------------------------------------------------------


def _request_row(db_session, *, tenant_id=TENANT, status="pending", created_at=0, notified_at=None):
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel

    row = ExternalFormRequestModel(
        m8f_tenant_id=tenant_id,
        reference_id=f"ref-{tenant_id}-{status}-{created_at}-{notified_at}",
        process_instance_id=901,
        task_guid="task-guid-1",
        recipient_user_id=1,
        email="recipient@example.test",
        external_form_url="https://forms.example/f1",
        status=status,
        expires_at_in_seconds=None,
        attempts=0,
        notified_at_in_seconds=notified_at,
        created_at=datetime.fromtimestamp(created_at, timezone.utc),
        updated_at=datetime.fromtimestamp(created_at, timezone.utc),
    )
    db_session.add(row)
    db_session.commit()
    return row


def test_notify_parks_a_request_when_the_tenant_has_no_smtp(app, db_session):
    """The bug this prevents: the sweep re-picked the row every 60s until attempts ran
    out, burning the retry budget on a configuration that cannot succeed."""
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session)

    with app.app_context():
        g.db_session = db_session
        token = set_context_tenant_id(TENANT)
        try:
            result = ExternalFormNotificationService.notify(row.id)
        finally:
            reset_context_tenant_id(token)

    assert result == "skipped:smtp_unconfigured"
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.smtp_unconfigured.value
    assert "Missing required settings" in (row.last_error or "")
    assert row.updated_at is not None
    assert row.updated_at != datetime.fromtimestamp(0, timezone.utc)


def test_atomic_claim_and_release_refresh_native_updated_at(app, db_session, monkeypatch):
    row = _request_row(db_session)
    initial_updated_at = row.updated_at

    monkeypatch.setattr(notification_service.time, "time", lambda: 1_800_000_000)
    with app.app_context():
        g.db_session = db_session
        assert ExternalFormNotificationService.claim(row.id) is True

    db_session.expire_all()
    claimed_updated_at = row.updated_at
    assert claimed_updated_at is not None
    assert claimed_updated_at != initial_updated_at

    monkeypatch.setattr(notification_service.time, "time", lambda: 1_800_000_001)
    with app.app_context():
        g.db_session = db_session
        ExternalFormNotificationService.release_failed(row.id, "SMTP unavailable")

    db_session.expire_all()
    assert row.updated_at is not None
    assert row.updated_at != claimed_updated_at


def test_notify_uses_the_rows_tenant_not_the_ambient_context(app, db_session, _tenant_smtp_secrets, monkeypatch):
    """A context/row tenant mismatch must never pick another tenant's SMTP config."""
    row = _request_row(db_session)
    sent_with = []
    monkeypatch.setattr(
        ExternalFormNotificationService, "send_email", staticmethod(lambda settings, *_: sent_with.append(settings))
    )

    with app.app_context():
        g.db_session = db_session
        token = set_context_tenant_id("other-tenant")
        try:
            result = ExternalFormNotificationService.notify(row.id)
        finally:
            reset_context_tenant_id(token)

    assert result == "sent"
    assert [settings["host"] for settings in sent_with] == ["smtp.example.test"]


def test_sweep_ignores_parked_requests(app, db_session):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    parked = _request_row(db_session, status=ExternalFormRequestStatus.smtp_unconfigured.value)
    owed = _request_row(db_session)

    with app.app_context():
        g.db_session = db_session
        candidates = ExternalFormNotificationService.sweep_candidates(now=10_000_000)

    # Row ids only: the reference id is the emailed link's credential.
    assert candidates == [(owed.id, TENANT)]
    assert parked.id not in {request_id for request_id, _tenant in candidates}


def test_revive_returns_parked_requests_to_the_queue(app, db_session, _tenant_smtp_secrets):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session, status=ExternalFormRequestStatus.smtp_unconfigured.value)
    row.attempts = 3
    row.last_error = "old failure"
    db_session.commit()

    with app.app_context():
        g.db_session = db_session
        revived = ExternalFormNotificationService.revive_smtp_unconfigured(tenant_id=TENANT)

    assert revived == 1
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.pending.value
    assert row.attempts == 0
    assert row.last_error is None
    assert row.updated_at is not None
    assert row.updated_at != datetime.fromtimestamp(0, timezone.utc)


def test_revive_does_not_cross_tenants(app, db_session):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    parked = ExternalFormRequestStatus.smtp_unconfigured.value
    mine = _request_row(db_session, status=parked)
    theirs = _request_row(db_session, tenant_id="other-tenant", status=parked)

    with app.app_context():
        g.db_session = db_session
        ExternalFormNotificationService.revive_smtp_unconfigured(tenant_id=TENANT)

    db_session.expire_all()
    assert mine.status == ExternalFormRequestStatus.pending.value
    assert theirs.status == parked


def test_smtp_configuration_status_reports_keys_never_values(app, _tenant_smtp_secrets):
    with app.app_context():
        status = ExternalFormNotificationService.smtp_configuration_status(TENANT)

    assert status["configured"] is True
    assert status["missing_required_keys"] == []
    assert "NATS_SMTP_HOST" in status["configured_keys"]
    serialized = repr(status)
    assert "smtp.example.test" not in serialized
    assert "noreply@example.test" not in serialized


def test_smtp_configuration_status_names_missing_required_keys(app, db_session):
    with app.app_context():
        status = ExternalFormNotificationService.smtp_configuration_status("tenant-without-smtp")

    assert status["configured"] is False
    assert set(status["missing_required_keys"]) == {"NATS_SMTP_HOST", "NATS_SMTP_FROM_EMAIL"}
    assert "Missing required settings" in status["reason"]


def test_tenants_with_parked_requests_lists_each_tenant_once(app, db_session):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    parked = ExternalFormRequestStatus.smtp_unconfigured.value
    _request_row(db_session, status=parked, created_at=1)
    _request_row(db_session, status=parked, created_at=2)
    _request_row(db_session, tenant_id="other-tenant", status=parked)

    with app.app_context():
        g.db_session = db_session
        tenants = ExternalFormNotificationService.tenants_with_parked_requests()

    assert sorted(tenants) == ["other-tenant", TENANT]


# ---------------------------------------------------------------------------
# the claim wrote 'notified' before the SMTP send, so a worker
# killed mid-send left a row that looked delivered: the sweep skipped it and resend
# answered 409. A claim is now 'sending' until the send returns, and a claim older
# than the lease belongs to a dead worker and is reclaimed by the sweep.
# ---------------------------------------------------------------------------


def test_a_claimed_request_is_sending_until_the_email_goes_out(app, db_session, _tenant_smtp_secrets, monkeypatch):
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel, ExternalFormRequestStatus

    row = _request_row(db_session)
    status_during_send = []

    def _send(*_args):
        status_during_send.append(db_session.query(ExternalFormRequestModel.status).filter_by(id=row.id).scalar())

    monkeypatch.setattr(ExternalFormNotificationService, "send_email", staticmethod(_send))
    with app.app_context():
        g.db_session = db_session
        token = set_context_tenant_id(TENANT)
        try:
            assert ExternalFormNotificationService.notify(row.id) == "sent"
        finally:
            reset_context_tenant_id(token)

    assert status_during_send == [ExternalFormRequestStatus.sending.value]
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.notified.value


def test_a_send_interrupted_by_a_worker_crash_is_swept_and_reclaimed(app, db_session, monkeypatch):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    sending = ExternalFormRequestStatus.sending.value
    lease = notification_service.SEND_LEASE_SECONDS
    crashed = _request_row(db_session, status=sending, notified_at=1_000)
    in_flight = _request_row(db_session, status=sending, notified_at=1_000 + lease, created_at=1)
    now = 1_000 + lease + 1

    with app.app_context():
        g.db_session = db_session
        candidates = ExternalFormNotificationService.sweep_candidates(now=now)
        monkeypatch.setattr(notification_service.time, "time", lambda: now)
        assert ExternalFormNotificationService.claim(crashed.id) is True
        assert ExternalFormNotificationService.claim(in_flight.id) is False

    assert [request_id for request_id, _tenant in candidates] == [crashed.id]


def test_a_failed_send_releases_the_claim_for_retry(app, db_session):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session)
    with app.app_context():
        g.db_session = db_session
        assert ExternalFormNotificationService.claim(row.id) is True
        ExternalFormNotificationService.release_failed(row.id, "SMTP unavailable")

    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.failed.value
    assert row.notified_at_in_seconds is None


def test_a_stale_send_is_parked_when_the_tenant_lost_its_smtp(app, db_session):
    """Otherwise every sweep would re-pick the stuck row and never park or send it."""
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session, status=ExternalFormRequestStatus.sending.value, notified_at=1)

    with app.app_context():
        g.db_session = db_session
        assert ExternalFormNotificationService.mark_smtp_unconfigured([row.id], "no SMTP") == [row.id]

    db_session.expire_all()
    assert (row.status, row.notified_at_in_seconds) == (ExternalFormRequestStatus.smtp_unconfigured.value, None)


def test_notify_retires_a_request_whose_task_has_closed(app, db_session, _tenant_smtp_secrets, monkeypatch):
    """never email a link for a task that can no longer be completed."""
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session)
    db_session.add(
        WorkItemModel(
            id=9601,
            m8f_tenant_id=TENANT,
            process_instance_id=row.process_instance_id,
            task_guid=row.task_guid,
            task_status="TERMINATED",
            completed=True,
        )
    )
    db_session.commit()
    sent = []
    monkeypatch.setattr(ExternalFormNotificationService, "send_email", staticmethod(lambda *args: sent.append(args)))

    with app.app_context():
        g.db_session = db_session
        token = set_context_tenant_id(TENANT)
        try:
            assert ExternalFormNotificationService.notify(row.id) == "skipped:task_closed"
        finally:
            reset_context_tenant_id(token)

    assert sent == []
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.cancelled.value


def test_a_request_parked_past_its_ttl_is_sent_with_a_fresh_expiry(app, db_session, _tenant_smtp_secrets, monkeypatch):
    """the link's TTL ran from row creation, so a request parked for
    missing SMTP expired before it was ever emailed and then sat as 'pending' forever.
    A link's lifetime now starts when its email is sent."""
    from m8flow_backend.config import external_form_link_ttl_seconds

    row = _request_row(db_session)
    row.expires_at_in_seconds = 1  # the creation-time expiry, long past
    db_session.commit()
    now = 2_000_000_000
    monkeypatch.setattr(ExternalFormNotificationService, "send_email", staticmethod(lambda *_args: None))
    monkeypatch.setattr(notification_service.time, "time", lambda: now)

    with app.app_context():
        g.db_session = db_session
        swept = [request_id for request_id, _tenant in ExternalFormNotificationService.sweep_candidates(now=now)]
        token = set_context_tenant_id(TENANT)
        try:
            result = ExternalFormNotificationService.notify(row.id)
        finally:
            reset_context_tenant_id(token)

    assert swept == [row.id]
    assert result == "sent"
    db_session.expire_all()
    assert row.expires_at_in_seconds == now + external_form_link_ttl_seconds()


# ---------------------------------------------------------------------------
# PR #249 review: SMTP accepted the email, then recording the send failed. The row
# stays 'sending' and, after the lease, the sweep would email it again.
# ---------------------------------------------------------------------------


def _notify_as_tenant(app, db_session, request_id):
    with app.app_context():
        g.db_session = db_session
        token = set_context_tenant_id(TENANT)
        try:
            return ExternalFormNotificationService.notify(request_id)
        finally:
            reset_context_tenant_id(token)


def test_a_send_whose_recording_fails_once_is_retried_not_resent(app, db_session, _tenant_smtp_secrets, monkeypatch):
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session)
    sends = []
    monkeypatch.setattr(ExternalFormNotificationService, "send_email", staticmethod(lambda *args: sends.append(args)))
    monkeypatch.setattr(notification_service.time, "sleep", lambda _seconds: None)
    real_mark_sent = ExternalFormNotificationService.mark_sent
    calls = []

    def flaky_mark_sent(cls, request_id):
        calls.append(request_id)
        if len(calls) == 1:
            raise RuntimeError("database blip")
        real_mark_sent(request_id)

    monkeypatch.setattr(ExternalFormNotificationService, "mark_sent", classmethod(flaky_mark_sent))

    assert _notify_as_tenant(app, db_session, row.id) == "sent"

    assert len(sends) == 1
    assert len(calls) == 2
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.notified.value


def test_an_unrecordable_send_is_reported_as_sent_and_alerted(app, db_session, _tenant_smtp_secrets, monkeypatch, caplog):
    """The email went out, so this is never a failed send. The row stays 'sending', and
    after the lease the sweep may email the same, still-valid link again: a duplicate is
    chosen over a lost email, and the error log says so."""
    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    row = _request_row(db_session)
    monkeypatch.setattr(ExternalFormNotificationService, "send_email", staticmethod(lambda *_args: None))
    monkeypatch.setattr(notification_service.time, "sleep", lambda _seconds: None)

    def broken_mark_sent(cls, request_id):
        raise RuntimeError("database down")

    monkeypatch.setattr(ExternalFormNotificationService, "mark_sent", classmethod(broken_mark_sent))

    with caplog.at_level("ERROR", logger="m8flow.external_forms.notification"):
        assert _notify_as_tenant(app, db_session, row.id) == "sent:unrecorded"

    assert "was sent but could not be recorded" in caplog.text
    db_session.expire_all()
    assert row.status == ExternalFormRequestStatus.sending.value
    with app.app_context():
        g.db_session = db_session
        after_lease = row.notified_at_in_seconds + notification_service.SEND_LEASE_SECONDS + 1
        swept = ExternalFormNotificationService.sweep_candidates(now=after_lease)
    assert row.id in {request_id for request_id, _tenant in swept}


def test_a_link_reissued_before_its_claim_is_emailed_with_the_new_link(app, db_session, _tenant_smtp_secrets, monkeypatch):
    """PR #249 review: notify() has loaded the row when an admin re-issues it. The claim
    still succeeds (the row is pending again), and the email must carry the new link."""
    from m8flow_backend.services.external_form_service import ExternalFormService

    row = _request_row(db_session)
    old_reference = row.reference_id
    real_claim = ExternalFormNotificationService.claim

    def claim_after_a_reissue(cls, request_id):
        ExternalFormService.reissue(request_id, tenant_id=TENANT)
        return real_claim(request_id)

    monkeypatch.setattr(ExternalFormNotificationService, "claim", classmethod(claim_after_a_reissue))
    bodies = []
    monkeypatch.setattr(
        ExternalFormNotificationService, "send_email", staticmethod(lambda _settings, _to, _subject, text, _html: bodies.append(text))
    )

    assert _notify_as_tenant(app, db_session, row.id) == "sent"

    db_session.expire_all()
    assert row.reference_id != old_reference
    assert f"ref={row.reference_id}" in bodies[0]
    assert old_reference not in bodies[0]


def test_notify_skips_an_unknown_request_id(app, db_session):
    with app.app_context():
        g.db_session = db_session
        assert ExternalFormNotificationService.notify(999_999) == "skipped:unknown_request"


def _add_configuration_variables(db_session, values: dict[str, str]) -> None:
    """Store NATS_SMTP_* as sensitive configuration variables, as the Configure NATS page does."""
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.secrets import named_values

    ensure_tenant(db_session, tenant_id=TENANT, slug=TENANT, name=TENANT)
    user = ensure_user(
        db_session,
        username="carol",
        service="https://example.test/realms/m8flow",
        service_id="carol",
    )
    for name, value in values.items():
        named_values.create_named_value(
            db_session,
            tenant_id=TENANT,
            body={"name": name, "value": value, "is_sensitive": True},
            user_id=user.id,
        )
    db_session.commit()


def test_sensitive_configuration_variables_configure_smtp_without_secrets(app, db_session):
    _add_configuration_variables(
        db_session,
        {"NATS_SMTP_HOST": "vars.example.test", "NATS_SMTP_FROM_EMAIL": "vars@example.test", "NATS_SMTP_PORT": "465"},
    )

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(TENANT)
        status = ExternalFormNotificationService.smtp_configuration_status(TENANT)

    assert settings is not None
    assert (settings["host"], settings["from_email"], settings["port"]) == ("vars.example.test", "vars@example.test", 465)
    assert status["configured"] is True
    assert {"NATS_SMTP_HOST", "NATS_SMTP_FROM_EMAIL", "NATS_SMTP_PORT"} <= set(status["configured_keys"])
    assert "vars.example.test" not in repr(status)


def test_a_configuration_variable_wins_over_the_legacy_secret(app, db_session, _tenant_smtp_secrets):
    _add_configuration_variables(db_session, {"NATS_SMTP_HOST": "vars.example.test"})

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(TENANT)

    # Host comes from the configuration variable; the rest still falls back to the secrets.
    assert settings is not None
    assert settings["host"] == "vars.example.test"
    assert settings["from_email"] == "noreply@example.test"


def test_an_unreadable_variable_is_reported_not_replaced_by_the_legacy_secret(app, db_session, _tenant_smtp_secrets):
    from m8flow_backend.models.named_value import NamedValueModel
    from m8flow_backend.secrets import delete_configuration_value

    _add_configuration_variables(db_session, {"NATS_SMTP_HOST": "vars.example.test"})
    row = db_session.query(NamedValueModel).filter_by(m8f_tenant_id=TENANT, name="NATS_SMTP_HOST").one()
    delete_configuration_value(db_session, tenant_id=TENANT, variable_id=row.provider_key)
    db_session.commit()

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(TENANT)
        status = ExternalFormNotificationService.smtp_configuration_status(TENANT)

    # The legacy NATS_SMTP_HOST secret still exists, but the variable is what the admin set.
    assert settings is None
    assert status["configured"] is False
    assert status["unreadable_keys"] == ["NATS_SMTP_HOST"]
    assert "NATS_SMTP_HOST" not in status["configured_keys"]
    assert "could not be read" in status["reason"]


def test_the_status_reads_each_stored_key_once(app, db_session, monkeypatch):
    from m8flow_backend.secrets import named_values

    _add_configuration_variables(
        db_session,
        {"NATS_SMTP_HOST": "vars.example.test", "NATS_SMTP_FROM_EMAIL": "vars@example.test", "NATS_SMTP_PORT": "465"},
    )
    reads: list[str] = []
    real = named_values.value_by_name

    def counting(session, *, tenant_id, name):
        reads.append(name)
        return real(session, tenant_id=tenant_id, name=name)

    monkeypatch.setattr(named_values, "value_by_name", counting)
    with app.app_context():
        status = ExternalFormNotificationService.smtp_configuration_status(TENANT)

    assert status["configured"] is True
    assert sorted(reads) == ["NATS_SMTP_FROM_EMAIL", "NATS_SMTP_HOST", "NATS_SMTP_PORT"]


def test_standard_variables_configure_starttls_and_ssl(app, db_session):
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.secrets import named_values

    ensure_tenant(db_session, tenant_id=TENANT, slug=TENANT, name=TENANT)
    user = ensure_user(db_session, username="erin", service="https://example.test/realms/m8flow", service_id="erin")
    for name, value in (
        ("NATS_SMTP_HOST", "vars.example.test"),
        ("NATS_SMTP_FROM_EMAIL", "vars@example.test"),
        ("NATS_SMTP_STARTTLS", True),
        ("NATS_SMTP_SSL", False),
    ):
        named_values.create_named_value(
            db_session, tenant_id=TENANT, body={"name": name, "value": value, "is_sensitive": False}, user_id=user.id
        )
    db_session.commit()

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(TENANT)

    assert settings is not None
    assert (settings["starttls"], settings["ssl"], settings["port"]) == (True, False, 587)


def test_named_values_stored_as_json_numbers_and_booleans_read_as_text(app, db_session):
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.secrets.named_values import create_named_value

    tenant = "json-value-tenant"
    ensure_tenant(db_session, tenant_id=tenant, slug=tenant, name=tenant)
    user = ensure_user(db_session, username="cara", service="https://example.test/realms/m8flow", service_id="cara")
    for name, value in (
        ("NATS_SMTP_HOST", "smtp.named.test"),
        ("NATS_SMTP_FROM_EMAIL", "noreply@named.test"),
        ("NATS_SMTP_PORT", 465.0),
        ("NATS_SMTP_SSL", True),
    ):
        create_named_value(db_session, tenant_id=tenant, body={"name": name, "value": value}, user_id=user.id)
    db_session.commit()

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(tenant)

    assert settings["port"] == 465
    assert settings["ssl"] is True


def test_a_named_value_wins_over_a_legacy_secret_of_the_same_name(app, db_session, _tenant_smtp_secrets):
    from m8flow_backend.identity import ensure_tenant
    from m8flow_backend.secrets.named_values import create_named_value

    ensure_tenant(db_session, tenant_id=TENANT, slug=TENANT, name=TENANT)
    create_named_value(
        db_session,
        tenant_id=TENANT,
        body={"name": "NATS_SMTP_HOST", "value": "smtp.named.test"},
        user_id=_tenant_smtp_secrets.id,
    )
    db_session.commit()

    with app.app_context():
        settings = ExternalFormNotificationService.resolve_smtp_settings(TENANT)

    # Host comes from the named value; the rest still fall back to the legacy secrets.
    assert settings["host"] == "smtp.named.test"
    assert settings["from_email"] == "noreply@example.test"
    assert settings["port"] == 2525


def test_configured_named_value_names_match_case_insensitively(app, db_session):
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.secrets.named_values import configured_named_value_names, create_named_value

    tenant = "case-tenant"
    ensure_tenant(db_session, tenant_id=tenant, slug=tenant, name=tenant)
    user = ensure_user(db_session, username="dev", service="https://example.test/realms/m8flow", service_id="dev")
    create_named_value(db_session, tenant_id=tenant, body={"name": "nats_smtp_host", "value": "h"}, user_id=user.id)
    db_session.commit()

    found = configured_named_value_names(
        db_session, tenant_id=tenant, names={"NATS_SMTP_HOST", "NATS_SMTP_FROM_EMAIL"}
    )

    assert found == {"NATS_SMTP_HOST"}


def test_parking_returns_only_the_rows_it_parked(app, db_session):
    """Portable without UPDATE ... RETURNING: a row another worker is sending, or one
    already delivered, is neither parked nor reported as parked."""
    import time

    from m8flow_backend.models.external_form_request import ExternalFormRequestStatus

    owed = _request_row(db_session, status=ExternalFormRequestStatus.pending.value)
    in_flight = _request_row(
        db_session, status=ExternalFormRequestStatus.sending.value, notified_at=int(time.time())
    )
    delivered = _request_row(db_session, status=ExternalFormRequestStatus.notified.value, notified_at=5)

    with app.app_context():
        g.db_session = db_session
        parked = ExternalFormNotificationService.mark_smtp_unconfigured(
            [owed.id, in_flight.id, delivered.id], "no SMTP"
        )
        assert ExternalFormNotificationService.mark_smtp_unconfigured([], "no SMTP") == []

    assert parked == [owed.id]
    db_session.expire_all()
    assert owed.status == ExternalFormRequestStatus.smtp_unconfigured.value
    assert in_flight.status == ExternalFormRequestStatus.sending.value
    assert delivered.status == ExternalFormRequestStatus.notified.value


def test_a_sensitive_named_value_resolves_whatever_case_it_was_saved_in(app, db_session):
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.secrets.named_values import create_named_value, resolve_named_value

    tenant = "sensitive-case-tenant"
    ensure_tenant(db_session, tenant_id=tenant, slug=tenant, name=tenant)
    user = ensure_user(db_session, username="eve", service="https://example.test/realms/m8flow", service_id="eve")
    create_named_value(
        db_session,
        tenant_id=tenant,
        body={"name": "Nats_Smtp_Password", "value": "s3cret", "is_sensitive": True},
        user_id=user.id,
    )
    db_session.commit()

    with app.app_context():
        assert resolve_named_value(db_session, tenant_id=tenant, name="NATS_SMTP_PASSWORD") == "s3cret"
