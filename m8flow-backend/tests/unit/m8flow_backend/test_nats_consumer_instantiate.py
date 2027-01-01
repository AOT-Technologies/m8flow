# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The NATS trigger consumer starts instances through m8flow_backend.workflow.

Regression: instantiate_process imported spiffworkflow_backend (not installed on this
branch), so every triggered event failed after authentication.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from m8flow_backend import catalog, identity

_CONSUMER_DIR = Path(__file__).resolve().parents[4] / "m8flow-nats-consumer"
_BPMN = Path(__file__).resolve().parents[2] / "fixtures" / "invoice_approval_poc.bpmn"
_SERVICE = "https://example.test/realms/m8flow"


@pytest.fixture
def consumer(app, monkeypatch, tmp_path):
    pytest.importorskip("nats")
    # Never read the developer's real .env into the test session.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_a, **_k: None)
    for key, value in {
        "M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR": str(tmp_path),
        "M8FLOW_NATS_URL": "nats://unused:4222",
        "M8FLOW_NATS_STREAM_NAME": "M8FLOW_EVENTS",
        "M8FLOW_NATS_SUBJECT": "m8flow.events.>",
        "M8FLOW_NATS_DURABLE_NAME": "test",
        "M8FLOW_NATS_FETCH_BATCH": "1",
        "M8FLOW_NATS_FETCH_TIMEOUT": "1",
        "M8FLOW_NATS_DEDUP_BUCKET": "test",
        "M8FLOW_NATS_DEDUP_TTL": "60",
        "M8FLOW_BACKEND_URL": "http://backend.test:6840",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.syspath_prepend(str(_CONSUMER_DIR))
    sys.modules.pop("trigger_event_consumer", None)
    module = importlib.import_module("trigger_event_consumer")
    monkeypatch.setattr(module, "flask_app", app)
    yield module
    sys.modules.pop("trigger_event_consumer", None)


def _seed(db_session, tmp_path):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = identity.ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    user = identity.ensure_user(db_session, username="admin", service=_SERVICE, service_id="admin-1")
    identity.ensure_membership(db_session, user, tenant)
    identity.sync_groups(db_session, user=user, group_identifiers=["t-acme:editor"], tenant_id="t-acme")
    ensure_v1_role(db_session, tenant_id="t-acme", role_name="admin", user_ids=(user.id,))
    catalog.save(
        db_session,
        path="group-a/flow-a",
        xml=_BPMN.read_text(encoding="utf-8"),
        tenant_id="t-acme",
        user_id=user.id,
    )
    db_session.commit()


def test_instantiates_and_records_the_audit_row_in_one_transaction(consumer, db_session, tmp_path):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel

    _seed(db_session, tmp_path)

    result = consumer.instantiate_process(
        "t-acme", "group-a/flow-a", "admin", {"invoice_id": "INV-1"}, {"event_id": "evt-1", "stream_seq": 9}
    )

    assert result["id"] and result["process_model_identifier"] == "group-a/flow-a"
    db_session.expire_all()
    audit = db_session.scalars(select(NatsEventAuditModel)).one()
    assert (audit.event_id, audit.outcome, audit.process_instance_id) == ("evt-1", "instantiated", result["id"])
    metadata = {
        row.key: row.value
        for row in db_session.scalars(
            select(ProcessInstanceMetadataModel).where(ProcessInstanceMetadataModel.process_instance_id == result["id"])
        )
    }
    assert metadata["invoice_id"] == "INV-1"
    assert metadata["_nats_initiator_username"] == "admin"


def test_event_values_reach_the_process_with_their_type_and_length(consumer, db_session, tmp_path):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel

    from m8flow_backend import workflow

    _seed(db_session, tmp_path)
    payload = {"reference": "123", "note": "x" * 5000, "items": [{"id": "1"}] * 100, "__m8f_applied:note": "x"}

    result = consumer.instantiate_process(
        "t-acme", "group-a/flow-a", "admin", payload, {"event_id": "evt-9", "stream_seq": 1}
    )

    db_session.expire_all()
    data = workflow._process_data(db_session, tenant_id="t-acme", process_instance_id=result["id"])
    assert {key: data.get(key) for key in ("reference", "note", "items")} == {
        key: payload[key] for key in ("reference", "note", "items")
    }
    stored = db_session.scalars(
        select(ProcessInstanceMetadataModel.key).where(ProcessInstanceMetadataModel.process_instance_id == result["id"])
    ).all()
    assert sorted(stored) == ["_nats_initiator_username", "items", "note", "reference"]


def test_nats_workers_do_not_import_spiffworkflow():
    import re

    for name in ("trigger_event_consumer.py", "notification_worker.py"):
        source = (_CONSUMER_DIR / name).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+spiffworkflow", source, re.MULTILINE), name


def test_starts_for_a_user_active_in_another_tenant_without_switching_them(consumer, db_session, tmp_path):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from m8flow_core.models.user import UserModel
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel

    _seed(db_session, tmp_path)
    user = db_session.scalars(select(UserModel).where(UserModel.username == "admin")).one()
    # Multi-org user whose last login was into another organization.
    identity.ensure_membership(db_session, user, identity.ensure_tenant(db_session, tenant_id="t-other", slug="other"))
    db_session.commit()

    result = consumer.instantiate_process(
        "t-acme", "group-a/flow-a", "admin", {"note": "x" * 5000}, {"event_id": "evt-2", "stream_seq": 3}
    )

    db_session.expire_all()
    assert db_session.scalars(select(NatsEventAuditModel)).one().process_instance_id == result["id"]
    note = db_session.scalars(
        select(ProcessInstanceMetadataModel.value).where(
            ProcessInstanceMetadataModel.process_instance_id == result["id"],
            ProcessInstanceMetadataModel.key == "note",
        )
    ).one()
    assert 0 < len(note) < 5000
    # The grant is temporary: the user stays active in, and only a member of, their own tenant.
    refreshed = db_session.get(UserModel, user.id)
    assert (refreshed.realm_identifier, refreshed.external_user_id) == ("t-other", None)


def test_a_failed_start_under_the_grant_is_rolled_back_not_committed(consumer, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.tenant import M8flowTenantModel
    from m8flow_core.models.user import UserModel

    _seed(db_session, tmp_path)
    user = db_session.scalars(select(UserModel).where(UserModel.username == "admin")).one()
    identity.ensure_membership(db_session, user, identity.ensure_tenant(db_session, tenant_id="t-other", slug="other"))
    db_session.commit()

    def failing_start(session, **_kwargs):
        identity.ensure_tenant(session, tenant_id="t-half-written")
        session.flush()
        raise RuntimeError("start failed midway")

    monkeypatch.setattr("m8flow_backend.workflow.start", failing_start)
    with pytest.raises(RuntimeError, match="midway"):
        consumer.instantiate_process("t-acme", "group-a/flow-a", "admin", {}, None)

    db_session.expire_all()
    assert db_session.get(M8flowTenantModel, "t-half-written") is None
    assert db_session.get(UserModel, user.id).external_user_id is None


def test_unknown_initiator_and_model_raise_the_classified_errors(consumer, db_session, tmp_path):
    _seed(db_session, tmp_path)

    with pytest.raises(consumer.ProcessModelNotFoundError):
        consumer.instantiate_process("t-acme", "group-a/missing", "admin", {}, None)
    with pytest.raises(consumer.InitiatorNotFoundError):
        consumer.instantiate_process("t-acme", "group-a/flow-a", "nobody-xyz", {}, None)


class _Message:
    def __init__(self, subject: str, body: dict, seq: int):
        self.subject = subject
        self.data = json.dumps(body).encode()
        self.headers = {}
        self.metadata = SimpleNamespace(sequence=SimpleNamespace(stream=seq))
        self.acked = False

    async def ack(self):
        self.acked = True


class _Nats:
    def __init__(self):
        self.replies = []

    async def publish(self, subject, body):
        self.replies.append((subject, json.loads(body)))


def test_a_forged_message_cannot_rewrite_another_tenants_history(consumer, db_session):
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel
    from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

    identity.ensure_tenant(db_session, tenant_id="t-victim", slug="victim")
    identity.ensure_tenant(db_session, tenant_id="t-evil", slug="evil")
    db_session.commit()
    NatsEventAuditService.record_queued(tenant_id="t-victim", event_id="victim-evt")
    # Published on the sender's own subject, claiming the victim's tenant and event id,
    # with a key that does not authenticate.
    forged = _Message(
        "m8flow.events.evil.trigger",
        {
            "id": "victim-evt",
            "tenant_id": "t-victim",
            "process_identifier": "group-a/flow-a",
            "username": "admin",
            "api_key": "m8f_bad.key",
        },
        seq=77,
    )

    asyncio.run(consumer.process_message(forged, None, _Nats()))

    db_session.expire_all()
    rows = {(r.m8f_tenant_id, r.event_id): r for r in db_session.scalars(select(NatsEventAuditModel))}
    assert (rows[("t-victim", "victim-evt")].outcome, rows[("t-victim", "victim-evt")].stream_seq) == ("queued", None)
    # The rejection is still recorded, under the tenant the subject names, and without the
    # username the unverified sender claimed.
    assert rows[("t-evil", "victim-evt")].outcome == "rejected_auth"
    assert rows[("t-evil", "victim-evt")].username is None
    assert forged.acked


def _tenant_editor(db_session, *, username: str, service: str, service_id: str):
    """A t-acme member as older code could leave it, inserted directly: ensure_user no
    longer mints a second row for the same Keycloak user."""
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.authorization import ensure_v1_role

    now = datetime.now(timezone.utc)
    user = UserModel(
        username=username,
        service=service,
        service_id=service_id,
        display_name=username,
        created_at=now,
        updated_at=now,
    )
    db_session.add(user)
    db_session.flush()
    tenant = identity.ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    identity.ensure_membership(db_session, user, tenant)
    identity.sync_groups(db_session, user=user, group_identifiers=["t-acme:editor"], tenant_id="t-acme")
    ensure_v1_role(db_session, tenant_id="t-acme", role_name="admin", user_ids=(user.id,))
    db_session.commit()
    return user


def test_one_keycloak_user_under_two_hosts_starts_as_the_row_logins_use(consumer, db_session, tmp_path):
    from m8flow_backend.integrations.auth import get_auth_provider

    _seed(db_session, tmp_path)
    login_issuer = get_auth_provider().default_issuer_claim()
    other_host = "http://keycloak-internal:8080/realms/" + login_issuer.rsplit("/realms/", 1)[1]
    login_row = _tenant_editor(db_session, username="twin", service=login_issuer, service_id="kc-twin")
    _tenant_editor(db_session, username="twin", service=other_host, service_id="kc-twin")

    started = consumer.instantiate_process("t-acme", "group-a/flow-a", "twin", {}, None)

    initiator = db_session.execute(
        text("SELECT process_initiator_id FROM process_instance WHERE id = :id"), {"id": started["id"]}
    ).scalar_one()
    assert initiator == login_row.id


def test_a_backend_signed_mirror_row_does_not_make_the_initiator_ambiguous(
    consumer, db_session, tmp_path, monkeypatch
):
    """The mirror row's service is the backend's own issuer, read from M8FLOW_BACKEND_URL."""
    _seed(db_session, tmp_path)
    real_row = _tenant_editor(
        db_session, username="mirrored", service="https://example.test/realms/m8flow", service_id="kc-m"
    )
    _tenant_editor(db_session, username="mirrored", service="http://backend.test:6840", service_id="local-m")

    started = consumer.instantiate_process("t-acme", "group-a/flow-a", "mirrored", {}, None)

    initiator = db_session.execute(
        text("SELECT process_initiator_id FROM process_instance WHERE id = :id"), {"id": started["id"]}
    ).scalar_one()
    assert initiator == real_row.id


def test_duplicate_rows_without_a_backend_url_fail_clearly(consumer, db_session, tmp_path, monkeypatch):
    """Without M8FLOW_BACKEND_URL a mirror row cannot be told apart, so say what to set."""
    _seed(db_session, tmp_path)
    monkeypatch.delenv("M8FLOW_BACKEND_URL", raising=False)
    _tenant_editor(db_session, username="unset", service="https://example.test/realms/m8flow", service_id="kc-u")
    _tenant_editor(db_session, username="unset", service="http://backend.test:6840", service_id="local-u")

    with pytest.raises(consumer.InitiatorNotFoundError, match="M8FLOW_BACKEND_URL"):
        consumer.instantiate_process("t-acme", "group-a/flow-a", "unset", {}, None)


def test_two_different_people_sharing_a_username_are_refused_as_ambiguous(consumer, db_session, tmp_path):
    _seed(db_session, tmp_path)
    _tenant_editor(db_session, username="dup", service="https://example.test/realms/m8flow", service_id="kc-a")
    _tenant_editor(db_session, username="dup", service="https://example.test/realms/m8flow", service_id="kc-b")

    with pytest.raises(consumer.InitiatorNotFoundError, match="ambiguous"):
        consumer.instantiate_process("t-acme", "group-a/flow-a", "dup", {}, None)


def _trigger_event(app, *, owner="admin", issued_at=None, signed=None, **fields):
    """A trigger for t-acme's group-a/flow-a as the backend publishes it: signed, naming a
    fresh key owned by `owner`, issued now unless `issued_at` says otherwise. `signed` fields
    are part of the signature; `fields` are applied after signing."""
    from m8flow_backend.services.nats_token_service import NatsTokenService

    with app.test_request_context("/"):
        key, _raw_key = NatsTokenService.create_named_key(tenant_id="t-acme", user_id=owner, label="test-key")
        key_id = key.id
    event = {
        "id": "evt-key-owner",
        "tenant_id": "t-acme",
        "tenant_slug": "acme",
        "process_identifier": "group-a/flow-a",
        "api_key_id": key_id,
        "payload": {},
        "reply_to": None,
        "issued_at": int(time.time()) if issued_at is None else issued_at,
        **(signed or {}),
    }
    event["signature"] = NatsTokenService.sign_trigger(event)
    return {**event, **fields}


@pytest.mark.parametrize("claim", [{"username": "u2"}, {}], ids=["names-another-user", "no-username"])
def test_a_trigger_starts_as_the_key_owner(consumer, app, db_session, tmp_path, claim):
    """a username in the message is the sender's claim; the key decides,
    for the initiator, the audit row and the instance metadata alike."""
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel

    _seed(db_session, tmp_path)
    owner = db_session.execute(text("SELECT id FROM user WHERE username = 'admin'")).scalar_one()
    _tenant_editor(db_session, username="u2", service=_SERVICE, service_id="u2-1")
    msg = _Message("m8flow.events.acme.trigger", _trigger_event(app, owner="admin", **claim), seq=1)

    asyncio.run(consumer.process_message(msg, None, _Nats()))

    db_session.expire_all()
    instance_id, initiator = db_session.execute(text("SELECT id, process_initiator_id FROM process_instance")).one()
    assert initiator == owner
    assert db_session.scalars(select(NatsEventAuditModel)).one().username == "admin"
    recorded = db_session.scalars(
        select(ProcessInstanceMetadataModel.value).where(
            ProcessInstanceMetadataModel.process_instance_id == instance_id,
            ProcessInstanceMetadataModel.key == "_nats_initiator_username",
        )
    ).one()
    assert recorded == "admin"
    assert msg.acked


def _keyed_trigger(consumer, app, event_id, business_key="ORD-1001"):
    """Process one trigger with a business key; returns the message and the reply to the backend."""
    signed = {"id": event_id, "business_key": business_key, "reply_to": f"_INBOX.m8flow.{event_id}"}
    msg = _Message("m8flow.events.acme.trigger", _trigger_event(app, signed=signed), seq=1)
    nats = _Nats()
    asyncio.run(consumer.process_message(msg, None, nats))
    [(subject, reply)] = nats.replies
    assert subject == signed["reply_to"]
    return msg, reply


def _audit_row(db_session, event_id):
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel

    db_session.expire_all()
    row = db_session.scalars(select(NatsEventAuditModel).where(NatsEventAuditModel.event_id == event_id)).one()
    return row.outcome, row.process_instance_id


def test_two_triggers_with_one_business_key_start_one_instance(consumer, app, db_session, tmp_path):
    from m8flow_backend import workflow
    from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

    _seed(db_session, tmp_path)
    _msg, first = _keyed_trigger(consumer, app, "evt-1")
    assert first["businessKey"] == "ORD-1001"
    assert _audit_row(db_session, "evt-1") == ("instantiated", first["id"])

    # The backend records the event as queued before publishing; the duplicate must close that row.
    NatsEventAuditService.record_queued(tenant_id="t-acme", event_id="evt-2")
    second_msg, second = _keyed_trigger(consumer, app, "evt-2")
    assert second_msg.acked
    assert second == {
        "duplicate": True,
        "message": "An active instance of group-a:flow-a already has business key ORD-1001",
        "processInstanceId": first["id"],
        "status": first["status"],
    }
    assert _audit_row(db_session, "evt-2") == ("duplicate", first["id"])
    assert db_session.execute(text("SELECT COUNT(*) FROM process_instance")).scalar_one() == 1

    owner = db_session.execute(text("SELECT id FROM user WHERE username = 'admin'")).scalar_one()
    workflow.terminate_instance(db_session, tenant_id="t-acme", process_instance_id=first["id"], user_id=owner)
    db_session.commit()
    _msg, third = _keyed_trigger(consumer, app, "evt-3")
    assert third["id"] != first["id"]


def test_a_retry_after_an_unanswered_trigger_finds_the_first_instance(consumer, app, db_session, tmp_path):
    """The backend stopped waiting (202), so nothing read the first reply."""
    _seed(db_session, tmp_path)

    class _GoneNats:
        async def publish(self, *_args):
            raise ConnectionError("no one listens")

    signed = {"business_key": "ORD-1001", "reply_to": "_INBOX.m8flow.gone"}
    asyncio.run(
        consumer.process_message(
            _Message("m8flow.events.acme.trigger", _trigger_event(app, signed=signed), seq=1), None, _GoneNats()
        )
    )
    instance_id = db_session.execute(text("SELECT id FROM process_instance")).scalar_one()

    _msg, retry = _keyed_trigger(consumer, app, "evt-retry")
    assert (retry["duplicate"], retry["processInstanceId"]) == (True, instance_id)


def test_a_failed_trigger_keeps_its_business_key(consumer, app, db_session, tmp_path):
    """The failed instance can still be retried or terminated, so a second trigger must not start another."""
    from m8flow_core.models.user import UserModel

    _seed(db_session, tmp_path)
    owner = db_session.scalars(select(UserModel).where(UserModel.username == "admin")).one()
    failing = _BPMN.with_name("failing_script_start.bpmn").read_text(encoding="utf-8")
    catalog.save(db_session, path="group-a/flow-a", xml=failing, tenant_id="t-acme", user_id=owner.id)
    db_session.commit()

    _msg, first = _keyed_trigger(consumer, app, "evt-1")
    assert first["error"] is True
    _msg, second = _keyed_trigger(consumer, app, "evt-2")
    assert second["duplicate"] is True
    assert db_session.execute(text("SELECT id FROM process_instance")).scalars().all() == [second["processInstanceId"]]


def test_a_key_whose_owner_no_longer_resolves_is_rejected_not_redirected(consumer, app, db_session, tmp_path):
    """The message's username is never a fallback: a key whose owner left the tenant starts
    nothing, even when the message names a valid member."""
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel, NatsEventOutcome

    _seed(db_session, tmp_path)
    msg = _Message("m8flow.events.acme.trigger", _trigger_event(app, owner="departed", username="admin"), seq=1)

    asyncio.run(consumer.process_message(msg, None, _Nats()))

    db_session.expire_all()
    assert db_session.execute(text("SELECT COUNT(*) FROM process_instance")).scalar_one() == 0
    audit = db_session.scalars(select(NatsEventAuditModel)).one()
    assert (audit.outcome, audit.username) == (NatsEventOutcome.user_not_found.value, "departed")
    assert msg.acked


def test_an_event_carrying_a_raw_api_key_is_rejected(consumer, app, db_session, tmp_path):
    """the old format put the raw key in the stream. The consumer no
    longer accepts it, so no client has a reason to keep publishing keys to the broker."""
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel, NatsEventOutcome
    from m8flow_backend.services.nats_token_service import NatsTokenService

    _seed(db_session, tmp_path)
    with app.test_request_context("/"):
        _key, raw_key = NatsTokenService.create_named_key(tenant_id="t-acme", user_id="admin", label="legacy")
    msg = _Message(
        "m8flow.events.acme.trigger",
        {
            "id": "evt-raw-key",
            "tenant_id": "t-acme",
            "tenant_slug": "acme",
            "process_identifier": "group-a/flow-a",
            "username": "admin",
            "api_key": raw_key,
        },
        seq=2,
    )

    asyncio.run(consumer.process_message(msg, None, _Nats()))

    db_session.expire_all()
    assert db_session.execute(text("SELECT COUNT(*) FROM process_instance")).scalar_one() == 0
    assert db_session.scalars(select(NatsEventAuditModel)).one().outcome == NatsEventOutcome.rejected_auth.value
    assert msg.acked


def test_an_altered_signed_event_is_rejected(consumer, app, db_session, tmp_path):
    """The signature covers what the backend authenticated: changing the process after
    signing is a forgery, not a trigger."""
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel, NatsEventOutcome

    _seed(db_session, tmp_path)
    msg = _Message(
        "m8flow.events.acme.trigger", _trigger_event(app, process_identifier="group-a/other-flow"), seq=3
    )

    asyncio.run(consumer.process_message(msg, None, _Nats()))

    db_session.expire_all()
    assert db_session.execute(text("SELECT COUNT(*) FROM process_instance")).scalar_one() == 0
    assert db_session.scalars(select(NatsEventAuditModel)).one().outcome == NatsEventOutcome.rejected_auth.value


def test_a_replayed_signed_event_is_rejected(consumer, app, db_session, tmp_path):
    """a captured signed event must not start the process again once it is
    older than the freshness window, even after the dedup bucket has forgotten its id."""
    from m8flow_backend.models.nats_event_audit import NatsEventAuditModel, NatsEventOutcome

    _seed(db_session, tmp_path)
    msg = _Message(
        "m8flow.events.acme.trigger", _trigger_event(app, issued_at=int(time.time()) - 3600), seq=4
    )

    asyncio.run(consumer.process_message(msg, None, _Nats()))

    db_session.expire_all()
    assert db_session.execute(text("SELECT COUNT(*) FROM process_instance")).scalar_one() == 0
    audit = db_session.scalars(select(NatsEventAuditModel)).one()
    # Its own outcome, so a consumer outage can be alerted on apart from forged events.
    assert audit.outcome == NatsEventOutcome.rejected_stale.value
    assert "replay" in audit.error_message
    assert msg.acked


@pytest.mark.parametrize(
    ("variable", "value", "error"),
    [
        ("M8FLOW_NATS_TOKEN_SALT", "changeme_nats_salt", RuntimeError),
        ("M8FLOW_NATS_TOKEN_SALT", "x" * 31, RuntimeError),
        ("M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS", "-1", ValueError),
        ("M8FLOW_BACKEND_URL", "", RuntimeError),
    ],
)
def test_the_consumer_refuses_to_start_when_every_trigger_would_be_refused(
    consumer, monkeypatch, variable, value, error
):
    """fail at boot, where a deploy notices, not on each message."""
    consumer.require_trigger_config()  # the valid test config starts

    monkeypatch.setenv(variable, value)
    with pytest.raises(error, match=variable):
        consumer.require_trigger_config()
