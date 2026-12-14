# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The notification worker's rejections must not rewrite another tenant's audit history.

A message that fails validation carries only claims: its tenant and the instance/task its
event id is built from are whatever the sender wrote.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from m8flow_backend.models.nats_event_audit import NatsEventAuditModel, NatsEventOutcome, NatsEventWorker
from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

_CONSUMER_DIR = Path(__file__).resolve().parents[4] / "m8flow-nats-consumer"


@pytest.fixture
def worker(app, monkeypatch):
    # Never read the developer's real .env into the test session.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("M8FLOW_NATS_URL", "nats://unused:4222")
    monkeypatch.syspath_prepend(str(_CONSUMER_DIR))
    sys.modules.pop("notification_worker", None)
    module = importlib.import_module("notification_worker")
    monkeypatch.setattr(module, "flask_app", app)
    yield module
    sys.modules.pop("notification_worker", None)


class _Message:
    def __init__(self, subject: str, body: dict, seq: int):
        self.subject = subject
        self.data = json.dumps(body).encode()
        self.metadata = SimpleNamespace(sequence=SimpleNamespace(stream=seq))
        self.acked = False

    async def ack(self):
        self.acked = True


def test_a_rejected_message_cannot_rewrite_another_tenants_row(worker, db_session):
    NatsEventAuditService.record_outcome(
        tenant_id="t-victim",
        event_id="extform-7-task-1",
        outcome=NatsEventOutcome.transient_error.value,
        worker=NatsEventWorker.notification_worker.value,
        error_message="smtp down",
    )
    # The subject names one tenant while the payload claims the victim's instance and task.
    forged = _Message(
        "m8flow.notifications.evil.external-form",
        {
            "tenant_id": "t-victim",
            "tenant_slug": "victim",
            "process_instance_id": 7,
            "task_guid": "task-1",
            "request_ids": [1],
        },
        seq=5,
    )

    asyncio.run(worker.process_message(forged))

    db_session.expire_all()
    victim = db_session.scalars(select(NatsEventAuditModel)).one()
    assert (victim.outcome, victim.error_message) == (NatsEventOutcome.transient_error.value, "smtp down")
    assert forged.acked


@pytest.mark.parametrize("not_sent", ["failed:Connection timed out", "skipped:smtp_unconfigured"])
def test_an_email_that_was_not_sent_is_audited_as_a_failure(worker, db_session, monkeypatch, not_sent):
    """notify() reports an unsent email as a result string instead of
    raising, so the event was audited as "Sent" and NATS tenant counts hid email failures."""
    results = {11: "sent", 12: not_sent}
    monkeypatch.setattr(worker, "_notify_one", lambda _tenant_id, request_id: results[request_id])
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {
            "tenant_id": "t1",
            "tenant_slug": "acme",
            "process_instance_id": 7,
            "task_guid": "task-1",
            "request_ids": [11, 12],
        },
        seq=3,
    )

    asyncio.run(worker.process_message(msg))

    db_session.expire_all()
    rows = {row.event_id: row for row in db_session.scalars(select(NatsEventAuditModel))}
    # One row per recipient: the sent email counts as sent, only the other as a failure.
    assert set(rows) == {"extform-7-task-1:11", "extform-7-task-1:12"}
    assert rows["extform-7-task-1:11"].outcome == NatsEventOutcome.instantiated.value
    assert rows["extform-7-task-1:12"].outcome == NatsEventOutcome.transient_error.value
    assert rows["extform-7-task-1:12"].error_message == not_sent


def test_a_sent_email_is_audited_as_sent(worker, db_session, monkeypatch):
    monkeypatch.setattr(worker, "_notify_one", lambda *_args: "sent")
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {"tenant_id": "t1", "tenant_slug": "acme", "process_instance_id": 8, "task_guid": "t", "request_ids": [1]},
        seq=4,
    )

    asyncio.run(worker.process_message(msg))

    db_session.expire_all()
    assert db_session.scalars(select(NatsEventAuditModel)).one().outcome == NatsEventOutcome.instantiated.value


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("sent:unrecorded", [NatsEventOutcome.instantiated.value]),
        ("skipped:task_closed", []),
        ("skipped:not_claimable", []),
        ("skipped:unknown_request", []),
    ],
)
def test_a_deliberate_skip_or_an_unrecorded_send_is_not_an_email_failure(
    worker, db_session, monkeypatch, result, expected
):
    """Pins notify()'s return codes against the audit: an email that went out counts as
    sent; one rightly not sent attempted nothing, so it is neither sent nor a failure."""
    monkeypatch.setattr(worker, "_notify_one", lambda *_args: result)
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {"tenant_id": "t1", "tenant_slug": "acme", "process_instance_id": 9, "task_guid": "t", "request_ids": [1]},
        seq=5,
    )

    asyncio.run(worker.process_message(msg))

    db_session.expire_all()
    assert [row.outcome for row in db_session.scalars(select(NatsEventAuditModel))] == expected


def test_a_requests_created_event_notifies_each_row_id(worker, db_session, monkeypatch):
    calls = []
    monkeypatch.setattr(
        worker, "_notify_one", lambda tenant_id, request_id: calls.append((tenant_id, request_id)) or "sent"
    )
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {
            "tenant_id": "t1",
            "tenant_slug": "acme",
            "process_instance_id": 7,
            "task_guid": "task-1",
            "request_ids": [11, 12],
        },
        seq=1,
    )

    asyncio.run(worker.process_message(msg))

    assert calls == [("t1", 11), ("t1", 12)]
    assert msg.acked


@pytest.mark.parametrize(
    "ids",
    [
        {"reference_ids": ["a-secret-link-reference"]},
        {"request_ids": [True]},
        {"request_ids": "12"},
        {"request_ids": 12},
    ],
    ids=["legacy-reference-ids", "bool", "string", "scalar"],
)
def test_a_legacy_or_malformed_event_is_discarded_for_the_sweep(worker, db_session, monkeypatch, ids):
    """Messages published before signed trigger payloads carry reference ids. They, and any event without a
    list of integer row ids, are dropped unread; the sweep emails the rows after the grace
    period, so nothing is lost on a rolling deploy."""
    calls = []
    monkeypatch.setattr(worker, "_notify_one", lambda *args: calls.append(args))
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {
            "tenant_id": "t1",
            "tenant_slug": "acme",
            "process_instance_id": 8,
            "task_guid": "task-1",
            **ids,
        },
        seq=2,
    )

    asyncio.run(worker.process_message(msg))

    assert calls == []
    assert msg.acked
    db_session.expire_all()
    audit = db_session.scalars(select(NatsEventAuditModel)).one()
    assert audit.outcome == NatsEventOutcome.invalid_payload.value



def test_a_discarded_legacy_event_leaves_its_row_for_the_sweep(worker, db_session):
    """dropping a pre-upgrade ``reference_ids`` message loses nothing. The
    row it named is left as created, so once the grace period passes the sweep claims it
    exactly as it would after a publish that never arrived."""
    from m8flow_backend.config import notification_sweep_grace_seconds
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    # As create_requests_for_task writes it; created_at comes from the insert listener.
    row = ExternalFormRequestModel(
        m8f_tenant_id="t1",
        reference_id="ref-legacy",
        process_instance_id=8,
        task_guid="task-1",
        recipient_user_id=1,
        email="recipient@example.test",
        external_form_url="https://forms.example/f1",
        status="pending",
        attempts=0,
    )
    db_session.add(row)
    db_session.commit()
    legacy = _Message(
        "m8flow.notifications.acme.external-form",
        {
            "tenant_id": "t1",
            "tenant_slug": "acme",
            "process_instance_id": 8,
            "task_guid": "task-1",
            "reference_ids": ["ref-legacy"],
        },
        seq=3,
    )

    asyncio.run(worker.process_message(legacy))

    assert legacy.acked
    db_session.expire_all()
    after_grace = int(row.created_at.timestamp()) + notification_sweep_grace_seconds() + 1
    assert (row.id, "t1") in ExternalFormNotificationService.sweep_candidates(now=after_grace)
    assert ExternalFormNotificationService.claim(row.id)

def test_the_sweep_notifies_by_row_id(worker, monkeypatch):
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    calls = []
    monkeypatch.setattr(worker, "_revive_reconfigured_tenants", lambda: None)
    monkeypatch.setattr(
        ExternalFormNotificationService, "sweep_candidates", classmethod(lambda cls: [(5, "t1"), (6, "t1")])
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "smtp_readiness",
        classmethod(lambda cls, tenant_id=None: {"ok": True, "reason": None}),
    )
    monkeypatch.setattr(
        worker, "_notify_one", lambda tenant_id, request_id: calls.append((tenant_id, request_id)) or "sent"
    )

    worker._run_sweep()

    assert calls == [("t1", 5), ("t1", 6)]


def test_the_sweep_parks_a_tenant_without_smtp_by_row_id(worker, monkeypatch):
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    parked = []
    monkeypatch.setattr(worker, "_revive_reconfigured_tenants", lambda: None)
    monkeypatch.setattr(
        ExternalFormNotificationService, "sweep_candidates", classmethod(lambda cls: [(5, "t1"), (6, "t1")])
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "smtp_readiness",
        classmethod(lambda cls, tenant_id=None: {"ok": False, "reason": "no SMTP"}),
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "mark_smtp_unconfigured",
        classmethod(lambda cls, request_ids, reason: parked.append((request_ids, reason)) or list(request_ids)),
    )
    monkeypatch.setattr(worker, "_notify_one", lambda *_args: pytest.fail("a parked tenant must not be emailed"))

    worker._run_sweep()

    assert parked == [([5, 6], "no SMTP")]


def test_without_nats_the_worker_still_runs_the_email_sweep(worker, app, monkeypatch):
    """the sweep reads only the database, so it must deliver external-form
    emails when NATS is off instead of the worker idling."""
    swept = []

    async def fake_sweep_loop():
        swept.append(True)

    monkeypatch.setitem(sys.modules, "m8flow_backend.app", SimpleNamespace(app=app))
    monkeypatch.setattr("m8flow_backend.config.nats_enabled", lambda: False)
    monkeypatch.setattr(worker, "NATS", lambda: pytest.fail("must not connect to NATS"))
    monkeypatch.setattr(worker, "sweep_loop", fake_sweep_loop)

    asyncio.run(worker.main())

    assert swept == [True]


def test_parked_emails_resume_once_the_tenant_adds_nats_configuration_variables(worker, db_session):
    """M8F-706: NATS email settings are configuration variables. A request parked because they
    were missing goes back to the queue on the next sweep once they are added, with no
    plain NATS_SMTP_* secrets involved."""
    from m8flow_backend.identity import ensure_tenant, ensure_user
    from m8flow_backend.models.external_form_request import ExternalFormRequestModel
    from m8flow_backend.secrets import named_values

    ensure_tenant(db_session, tenant_id="t1", slug="acme", name="Acme")
    user = ensure_user(db_session, username="fay", service="https://example.test/realms/m8flow", service_id="fay")
    row = ExternalFormRequestModel(
        m8f_tenant_id="t1",
        reference_id="ref-parked",
        process_instance_id=9,
        task_guid="task-9",
        recipient_user_id=1,
        email="recipient@example.test",
        external_form_url="https://forms.example/f9",
        status="smtp_unconfigured",
        attempts=0,
    )
    db_session.add(row)
    db_session.commit()

    worker._revive_reconfigured_tenants()
    db_session.expire_all()
    assert db_session.get(ExternalFormRequestModel, row.id).status == "smtp_unconfigured"

    for name, value in (("NATS_SMTP_HOST", "smtp.example.test"), ("NATS_SMTP_FROM_EMAIL", "noreply@example.test")):
        named_values.create_named_value(
            db_session, tenant_id="t1", body={"name": name, "value": value, "is_sensitive": True}, user_id=user.id
        )
    db_session.commit()

    worker._revive_reconfigured_tenants()
    db_session.expire_all()
    assert db_session.get(ExternalFormRequestModel, row.id).status == "pending"


def test_sweep_attempts_are_audited_per_email(worker, db_session, monkeypatch):
    """Retries, revivals and resends go out through the sweep, not a NATS event; without
    their own rows the NATS Tenants email counts missed them."""
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    results = {5: "sent", 6: "failed:Name or service not known", 7: "skipped:task_closed"}
    monkeypatch.setattr(worker, "_revive_reconfigured_tenants", lambda: None)
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "sweep_candidates",
        classmethod(lambda cls: [(5, "t1"), (6, "t1"), (7, "t1")]),
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "smtp_readiness",
        classmethod(lambda cls, tenant_id=None: {"ok": True, "reason": None}),
    )
    monkeypatch.setattr(worker, "_notify_one", lambda _tenant_id, request_id: results[request_id])

    worker._run_sweep()
    worker._run_sweep()

    db_session.expire_all()
    rows = list(db_session.scalars(select(NatsEventAuditModel)))
    # Two passes, two attempts each for 5 and 6 -- every attempt is its own row -- and
    # nothing for the deliberately skipped 7.
    assert sorted((row.event_id.rsplit(":", 1)[1], row.outcome) for row in rows) == [
        ("5", NatsEventOutcome.instantiated.value),
        ("5", NatsEventOutcome.instantiated.value),
        ("6", NatsEventOutcome.transient_error.value),
        ("6", NatsEventOutcome.transient_error.value),
    ]
    assert all(row.worker == NatsEventWorker.notification_worker.value for row in rows)


def test_sweep_parking_is_audited_as_email_failures(worker, db_session, monkeypatch):
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    monkeypatch.setattr(worker, "_revive_reconfigured_tenants", lambda: None)
    monkeypatch.setattr(
        ExternalFormNotificationService, "sweep_candidates", classmethod(lambda cls: [(5, "t1"), (6, "t1")])
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "smtp_readiness",
        classmethod(lambda cls, tenant_id=None: {"ok": False, "reason": "no SMTP"}),
    )
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "mark_smtp_unconfigured",
        # Request 6 was claimed by the event fast path meanwhile, so only 5 is parked.
        classmethod(lambda cls, request_ids, reason: [5]),
    )

    worker._run_sweep()

    db_session.expire_all()
    rows = list(db_session.scalars(select(NatsEventAuditModel)))
    assert [row.event_id.rsplit(":", 1)[1] for row in rows] == ["5"]
    assert rows[0].outcome == NatsEventOutcome.transient_error.value
    assert rows[0].error_message == "skipped:smtp_unconfigured"


def _raise(*_args):
    raise RuntimeError("smtp exploded")


def test_a_notify_that_raises_is_audited_as_a_failure_on_the_event_path(worker, db_session, monkeypatch):
    """`result` must be set on the exception path too, or the audit write would hit an
    UnboundLocalError inside the worker loop."""
    monkeypatch.setattr(worker, "_notify_one", _raise)
    msg = _Message(
        "m8flow.notifications.acme.external-form",
        {"tenant_id": "t1", "tenant_slug": "acme", "process_instance_id": 9, "task_guid": "t", "request_ids": [4]},
        seq=8,
    )

    asyncio.run(worker.process_message(msg))

    db_session.expire_all()
    row = db_session.scalars(select(NatsEventAuditModel)).one()
    assert row.outcome == NatsEventOutcome.transient_error.value
    assert row.error_message.startswith("failed:")
    assert msg.acked


def test_a_notify_that_raises_is_audited_as_a_failure_on_the_sweep(worker, db_session, monkeypatch):
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    monkeypatch.setattr(worker, "_revive_reconfigured_tenants", lambda: None)
    monkeypatch.setattr(ExternalFormNotificationService, "sweep_candidates", classmethod(lambda cls: [(4, "t1")]))
    monkeypatch.setattr(
        ExternalFormNotificationService,
        "smtp_readiness",
        classmethod(lambda cls, tenant_id=None: {"ok": True, "reason": None}),
    )
    monkeypatch.setattr(worker, "_notify_one", _raise)

    worker._run_sweep()

    db_session.expire_all()
    row = db_session.scalars(select(NatsEventAuditModel)).one()
    assert row.outcome == NatsEventOutcome.transient_error.value
    assert row.error_message.startswith("failed:")
