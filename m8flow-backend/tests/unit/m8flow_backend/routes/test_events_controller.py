# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""POST /m8flow/events/m8flow-trigger publishes the key's id, never the raw key."""

from __future__ import annotations

import pytest

from m8flow_backend.identity import ensure_tenant
from m8flow_backend.services.nats_service import NatsService
from m8flow_backend.services.nats_token_service import NatsTokenService


def test_the_trigger_publishes_the_key_id_not_the_raw_key(app, client, db_session, monkeypatch):
    ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    db_session.commit()
    with app.test_request_context("/"):
        key, raw_key = NatsTokenService.create_named_key(tenant_id="t-acme", user_id="admin", label="k")
        key_id = key.id
    published = {}

    def _publish_event(**kwargs):
        published.update(kwargs)
        return {
            "id": "e1",
            "subject": "m8flow.events.acme.trigger",
            "tenant_id": "t-acme",
            "tenant_slug": "acme",
            "process_identifier": kwargs["process_identifier"],
            "api_key_id": kwargs["authenticated"].key_id,
            "payload": kwargs["payload"],
            "reply_to": "_INBOX.m8flow.e1",
            "signature": "sig",
            "process_instance": {"id": 7},
        }

    monkeypatch.setattr(NatsService, "publish_event", staticmethod(_publish_event))

    response = client.post(
        "/v1.0/m8flow/events/m8flow-trigger",
        json={"processIdentifier": "group-a/flow-a", "data": {"amount": 1}},
        headers={"X-M8FLOW-NATS-API-Key": raw_key},
    )

    assert response.status_code == 200, response.get_json()
    # Identity travels only as the authenticated key; there is no caller-chosen username.
    assert (published["authenticated"].key_id, published["authenticated"].created_by) == (key_id, "admin")
    assert "username" not in published
    assert raw_key not in repr(published)
    # The echo to the caller drops the internal routing and signing fields.
    event = response.get_json()["data"]["event"]
    assert not {"api_key_id", "signature", "reply_to", "tenant_id", "tenant_slug"} & event.keys()


@pytest.fixture
def trigger(app, client, db_session, monkeypatch):
    """POST a trigger whose consumer gives ``reply``; returns the response and what was published."""
    ensure_tenant(db_session, tenant_id="t-acme", slug="acme")
    db_session.commit()
    with app.test_request_context("/"):
        _key, raw_key = NatsTokenService.create_named_key(tenant_id="t-acme", user_id="admin", label="k")

    def post(reply, *, headers=None, version="v1.0", **body):
        published = []

        def _publish_event(**kwargs):
            published.append(kwargs)
            return {"id": "e1", "process_instance": reply}

        monkeypatch.setattr(NatsService, "publish_event", staticmethod(_publish_event))
        response = client.post(
            f"/{version}/m8flow/events/m8flow-trigger",
            json={"processIdentifier": "group-a/flow-a", **body},
            headers={"X-M8FLOW-NATS-API-Key": raw_key, **(headers or {})},
        )
        return response, published

    return post


@pytest.mark.parametrize("version", ["v1.0", "v2.0"])
@pytest.mark.parametrize(
    "sent",
    [{"businessKey": " ORD-1001 "}, {"headers": {"X-M8FLOW-Business-Key": "ORD-1001"}}],
    ids=["body", "header"],
)
def test_the_trigger_publishes_the_business_key(trigger, sent, version):
    response, [published] = trigger({"id": 7, "businessKey": "ORD-1001"}, version=version, **sent)

    assert response.status_code == 200, response.get_json()
    assert published["business_key"] == "ORD-1001"
    assert response.get_json()["data"]["process_instance"]["businessKey"] == "ORD-1001"


def test_a_trigger_for_an_unfinished_business_key_is_a_409(trigger):
    message = "An active instance of group-a:flow-a already has business key ORD-1001"
    response, _published = trigger(
        {"duplicate": True, "message": message, "processInstanceId": 7, "status": "waiting"}, businessKey="ORD-1001"
    )

    assert response.status_code == 409
    assert response.get_json() == {
        "error_code": "duplicate_business_key", "message": message, "processInstanceId": 7, "status": "waiting",
    }


@pytest.mark.parametrize(
    ("body", "headers", "error_code"),
    [
        ({"businessKey": "  "}, {}, "validation_error"),
        ({"businessKey": "ORD-1"}, {"X-M8FLOW-Business-Key": "ORD-2"}, "business_key_conflict"),
    ],
    ids=["blank", "different"],
)
def test_an_invalid_business_key_publishes_nothing(trigger, body, headers, error_code):
    response, published = trigger(None, headers=headers, **body)

    assert (response.status_code, response.get_json()["error_code"]) == (400, error_code)
    assert published == []


def test_a_keyed_trigger_without_a_reply_is_still_accepted(trigger):
    response, [published] = trigger(None, businessKey="ORD-1001")
    assert response.status_code == 202
    assert published["business_key"] == "ORD-1001"
