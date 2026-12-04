# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for NatsMonitoringService.

The /jsz and /varz fixtures were captured from a live NATS 2.10 server, so these tests
assert against the broker's real response shape rather than against the documentation.
Three things that capture settled, each locked below:

- ``state.num_deleted`` is absent unless deletions have occurred
- ``consumer_detail[].push_bound`` is absent for pull consumers, not present as null
- KV buckets appear as ordinary ``KV_``-prefixed streams

Tests cover:
- normalize_jsz: stream/consumer flattening, derived lag arithmetic, internal-stream
  flagging, totals that exclude JetStream plumbing
- normalize_varz: health derived from /healthz, counter passthrough
- HTTP failures (timeout, 5xx, non-JSON, disabled) all surfacing as 503, never 500
- message serialization: redaction before truncation, credential field and header names,
  undecodable bytes, header stringification
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from m8flow_backend.errors import ApiError
from m8flow_backend.services import nats_monitoring_service as module
from m8flow_backend.services.nats_monitoring_service import (
    NatsMonitoringService,
    stream_is_internal,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _response(url: str, status: int, *, json_body=None, text: str | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.url = url
    response._content = (json.dumps(json_body) if text is None else text).encode("utf-8")
    return response


def _fixture(name: str) -> dict:
    with open(FIXTURES / name, encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture
def jsz() -> dict:
    return _fixture("nats_jsz.json")


@pytest.fixture
def varz() -> dict:
    return _fixture("nats_varz.json")


@pytest.fixture
def enabled(monkeypatch):
    """Monitoring switched on and pointed at a stub host."""
    monkeypatch.setattr(module, "nats_monitoring_enabled", lambda: True)
    monkeypatch.setattr(module, "nats_monitoring_url", lambda: "http://nats:8222")


class TestStreamIsInternal:
    def test_flags_kv_and_object_store_streams(self):
        assert stream_is_internal("KV_m8flow-dedup") is True
        assert stream_is_internal("OBJ_uploads") is True

    def test_leaves_event_streams_alone(self):
        assert stream_is_internal("M8FLOW_EVENTS") is False
        assert stream_is_internal("M8FLOW_NOTIFICATIONS") is False

    def test_tolerates_a_missing_name(self):
        assert stream_is_internal(None) is False
        assert stream_is_internal("") is False


class TestNormalizeJsz:
    def test_flattens_streams_from_account_details(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)

        names = {s["name"] for s in result["streams"]}
        assert "M8FLOW_EVENTS" in names
        assert "M8FLOW_NOTIFICATIONS" in names

    def test_passes_through_stream_config_and_message_timestamps(self, jsz):
        stream = NatsMonitoringService.normalize_jsz(jsz)["streams"][0]
        raw = jsz["account_details"][0]["stream_detail"][0]

        assert stream["firstTs"] == raw["state"]["first_ts"]
        assert stream["lastTs"] == raw["state"]["last_ts"]
        assert stream["config"] == {
            "retention": "limits",
            "storage": "file",
            "replicas": 1,
            "maxAgeSeconds": 0,
            "maxMsgs": -1,
            "maxBytes": -1,
            "maxMsgSize": -1,
            "maxMsgsPerSubject": -1,
            "maxConsumers": -1,
            "discard": "old",
            # 120s, reported by NATS in nanoseconds.
            "duplicateWindowSeconds": 120,
            "compression": "none",
            "sealed": False,
            "denyDelete": False,
            "denyPurge": False,
        }

    def test_derives_stream_lag_from_sequence_distance(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)
        stream = next(s for s in result["streams"] if s["name"] == "M8FLOW_EVENTS")
        consumer = stream["consumers"][0]

        assert consumer["streamLag"] == stream["lastSeq"] - consumer["deliveredStreamSeq"]

    def test_derives_ack_lag_from_the_ack_floor(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)
        consumer = next(
            s for s in result["streams"] if s["name"] == "M8FLOW_EVENTS"
        )["consumers"][0]

        assert consumer["ackLag"] == (
            consumer["deliveredStreamSeq"] - consumer["ackFloorStreamSeq"]
        )

    def test_derived_lag_agrees_with_the_brokers_own_counters(self, jsz):
        """For an unfiltered consumer the broker's num_pending/num_ack_pending and our
        derived sequence arithmetic must agree; if they diverge one of them is wrong."""
        result = NatsMonitoringService.normalize_jsz(jsz)
        for stream in result["streams"]:
            for consumer in stream["consumers"]:
                if consumer["filterSubject"] in (None, "", stream["subjects"]):
                    assert consumer["streamLag"] == consumer["pending"]
                    assert consumer["ackLag"] == consumer["unacked"]

    def test_lag_never_goes_negative(self):
        """A consumer can report a delivered sequence ahead of the snapshot's last_seq,
        because the two counters are not read atomically."""
        payload = {
            "account_details": [
                {
                    "name": "$G",
                    "stream_detail": [
                        {
                            "name": "S",
                            "state": {"last_seq": 5},
                            "consumer_detail": [
                                {
                                    "name": "c",
                                    "delivered": {"stream_seq": 9},
                                    "ack_floor": {"stream_seq": 12},
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        consumer = NatsMonitoringService.normalize_jsz(payload)["streams"][0]["consumers"][0]

        assert consumer["streamLag"] == 0
        assert consumer["ackLag"] == 0

    def test_flags_kv_streams_and_excludes_them_from_totals(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)

        internal = [s for s in result["streams"] if s["isInternal"]]
        assert internal, "fixture should contain the KV_ dedup bucket"
        assert all(s["name"].startswith("KV_") for s in internal)

        assert result["totals"]["internalStreams"] == len(internal)
        assert result["totals"]["streams"] == len(result["streams"]) - len(internal)
        # KV messages must not pad the event-traffic total.
        assert result["totals"]["messages"] == sum(
            s["messages"] for s in result["streams"] if not s["isInternal"]
        )

    def test_internal_streams_sort_last(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)
        flags = [s["isInternal"] for s in result["streams"]]

        assert flags == sorted(flags), "event streams should come before plumbing"

    def test_defaults_num_deleted_when_the_broker_omits_it(self, jsz):
        """The live response has no num_deleted until something is deleted."""
        stream = next(s for s in jsz["account_details"][0]["stream_detail"])
        assert "num_deleted" not in stream["state"]

        result = NatsMonitoringService.normalize_jsz(jsz)
        assert all(s["numDeleted"] == 0 for s in result["streams"])

    def test_tolerates_a_missing_push_bound(self, jsz):
        """push_bound is absent from the fixture for pull consumers, which is all m8flow
        uses, rather than present-and-null -- and it is not read by normalize_jsz at all, so
        this just locks that its absence stays harmless if that ever changes."""
        NatsMonitoringService.normalize_jsz(jsz)  # must not raise

    def test_survives_an_empty_response(self):
        result = NatsMonitoringService.normalize_jsz({})

        assert result["streams"] == []
        assert result["totals"]["streams"] == 0
        assert result["totals"]["pending"] == 0

    def test_pending_totals_sum_across_consumers(self, jsz):
        result = NatsMonitoringService.normalize_jsz(jsz)

        assert result["totals"]["pending"] == sum(
            c["pending"]
            for s in result["streams"]
            if not s["isInternal"]
            for c in s["consumers"]
        )


class TestNormalizeVarz:
    def test_reports_healthy_only_when_healthz_says_ok(self, varz):
        assert NatsMonitoringService.normalize_varz(varz, {"status": "ok"})["healthy"] is True
        assert NatsMonitoringService.normalize_varz(varz, {"status": "error"})["healthy"] is False
        assert NatsMonitoringService.normalize_varz(varz, None)["healthy"] is False

    def test_passes_through_counters(self, varz):
        result = NatsMonitoringService.normalize_varz(varz, {"status": "ok"})

        assert result["version"] == varz["version"]
        assert result["inMsgs"] == varz["in_msgs"]
        assert result["outMsgs"] == varz["out_msgs"]
        assert result["slowConsumers"] == varz["slow_consumers"]
        assert result["memoryBytes"] == varz["mem"]

    def test_missing_counters_become_zero_not_none(self):
        result = NatsMonitoringService.normalize_varz({}, {"status": "ok"})

        assert result["inMsgs"] == 0
        assert result["connections"] == 0
        assert result["slowConsumers"] == 0


class TestBrokerFailuresBecome503:
    """A broker that is down must never surface as a 500."""

    def test_timeout(self, enabled, monkeypatch):
        def _timeout(*_a, **_k):
            raise requests.ConnectTimeout("too slow")

        monkeypatch.setattr(module.requests, "get", _timeout)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.streams()
        assert exc.value.status_code == 503

    def test_connection_refused(self, enabled, monkeypatch):
        def _refused(*_a, **_k):
            raise requests.ConnectionError("connection refused")

        monkeypatch.setattr(module.requests, "get", _refused)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.streams()
        assert exc.value.status_code == 503

    def test_unreachable_server_message_is_readable_not_a_stack_trace(self, enabled, monkeypatch):
        """The raw requests error ("HTTPConnectionPool(host='nats', ...) NameResolutionError")
        names internal hosts; the UI gets a plain explanation and the detail stays in logs."""

        def _dns_failure(*_a, **_k):
            raise requests.ConnectionError(
                "HTTPConnectionPool(host='nats', port=8222): Max retries exceeded "
                "(Caused by NameResolutionError(\"Failed to resolve 'nats'\"))"
            )

        monkeypatch.setattr(module.requests, "get", _dns_failure)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.overview()
        assert exc.value.error_code == "nats_monitoring_unavailable"
        assert exc.value.message.startswith("The NATS server is not reachable.")
        assert "HTTPConnectionPool" not in exc.value.message
        assert "host=" not in exc.value.message

    def test_http_error_status(self, enabled, monkeypatch):
        def _server_error(url, **_k):
            return _response(url, 500, json_body={})

        monkeypatch.setattr(module.requests, "get", _server_error)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.streams()
        assert exc.value.status_code == 503

    def test_non_json_body(self, enabled, monkeypatch):
        """Something other than NATS answering on that port."""

        def _html(url, **_k):
            return _response(url, 200, text="<html>nope</html>")

        monkeypatch.setattr(module.requests, "get", _html)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.streams()
        assert exc.value.status_code == 503

    def test_disabled_monitoring(self, monkeypatch):
        monkeypatch.setattr(module, "nats_monitoring_enabled", lambda: False)

        with pytest.raises(ApiError) as exc:
            NatsMonitoringService.streams()
        assert exc.value.status_code == 503
        assert exc.value.error_code == "nats_monitoring_disabled"


class TestFetchesRealEndpoints:
    def test_streams_asks_for_consumers_and_config(self, enabled, monkeypatch, jsz):
        """Without streams=1&consumers=1 the response carries no detail at all."""
        seen: list[str] = []

        def _capture(url, **_k):
            seen.append(url)
            return _response(url, 200, json_body=jsz)

        monkeypatch.setattr(module.requests, "get", _capture)
        NatsMonitoringService.streams()

        assert len(seen) == 1
        assert "streams=1" in seen[0]
        assert "consumers=1" in seen[0]
        assert "config=1" in seen[0]

    def test_overview_still_renders_when_healthz_fails(self, enabled, monkeypatch, varz, jsz):
        """A reachable broker with an unhappy healthz should report status, not collapse."""

        def _route(url, **_k):
            if "/healthz" in url:
                return _response(url, 503, json_body={})
            if "/jsz" in url:
                return _response(url, 200, json_body=jsz)
            return _response(url, 200, json_body=varz)

        monkeypatch.setattr(module.requests, "get", _route)
        result = NatsMonitoringService.overview()

        assert result["healthy"] is False
        assert result["status"] == "unknown"
        assert result["version"] == varz["version"]


class _RawMessage:
    def __init__(self, data: bytes, headers: dict | None = None):
        self.data = data
        self.headers = headers or {}
        self.subject = "m8flow.events.acme.trigger"
        self.seq = 7
        self.time = "2026-08-03T10:00:00Z"


class TestSerializeMessage:
    def test_returns_utf8_payloads_as_text(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)

        result = NatsMonitoringService._serialize_message(_RawMessage(b'{"a":1}'), 7)

        assert result["payload"] == '{"a":1}'
        assert result["encoding"] == "utf-8"
        assert result["truncated"] is False
        assert result["sizeBytes"] == 7

    def test_truncates_to_the_preview_cap_and_says_so(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 10)

        result = NatsMonitoringService._serialize_message(_RawMessage(b"x" * 100), 7)

        assert result["truncated"] is True
        assert len(result["payload"]) == 10
        # The reported size is the real one, not the truncated one.
        assert result["sizeBytes"] == 100

    def test_undecodable_bytes_are_replaced_and_the_rest_still_redacted(self, monkeypatch):
        # A base64 fallback would hand the browser raw bytes that were never redacted.
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)

        result = NatsMonitoringService._serialize_message(_RawMessage(b'\xff{"api_key": "m8f_x.secret"}'), 7)

        assert result["encoding"] == "utf-8"
        assert result["payload"] == '\ufffd{"api_key": "[redacted]"}'
        json.dumps(result)

    def test_redacts_even_when_the_cap_splits_a_multibyte_character(self, monkeypatch):
        # The secret is exactly as long as "[redacted]", so a cut one byte into the first
        # two-byte character lands mid-character both before and after redaction.
        body = '{"api_key": "m8f_x.SECR", "name": "'.encode() + "\u00e9".encode() * 50 + b'"}'
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: body.index(b"\xc3") + 1)

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert result["encoding"] == "utf-8"
        assert result["truncated"] is True
        assert result["payload"] == '{"api_key": "[redacted]", "name": "'

    def test_redacts_credential_fields_by_name(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)
        body = json.dumps(
            {"client_secret": "s1", "private_key": "s2", "x-api-key": "s3", "db_password": "s4", "note": "keep"}
        ).encode()

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert json.loads(result["payload"]) == {
            "client_secret": "[redacted]",
            "private_key": "[redacted]",
            "x-api-key": "[redacted]",
            "db_password": "[redacted]",
            "note": "keep",
        }

    def test_redacts_credential_headers(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)

        result = NatsMonitoringService._serialize_message(
            _RawMessage(b"{}", {"Authorization": "Bearer abc", "Nats-Msg-Id": "abc"}), 7
        )

        assert result["headers"] == {"Authorization": "[redacted]", "Nats-Msg-Id": "abc"}

    def test_redacts_the_publisher_api_key(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)
        body = b'{"id": "e1", "api_key": "m8f_secret.value", "payload": {"Token": "t\\"x"}}'

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert "m8f_secret" not in result["payload"]
        assert json.loads(result["payload"]) == {
            "id": "e1",
            "api_key": "[redacted]",
            "payload": {"Token": "[redacted]"},
        }

    def test_redacts_external_form_reference_ids(self, monkeypatch):
        # Notification events published before signed trigger payloads carried the secure-link credential,
        # and the stream still holds them.
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)
        body = json.dumps(
            {"task_guid": "t1", "reference_ids": ["link-secret"], "request_ids": [7], "user_preference_id": 3}
        ).encode()

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert json.loads(result["payload"]) == {
            "task_guid": "t1",
            "reference_ids": "[redacted]",
            "request_ids": [7],
            # "preference_id" merely contains the name; it is business data, not the link token.
            "user_preference_id": 3,
        }

    def test_redacts_an_api_key_cut_off_by_the_preview_cap(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 24)

        result = NatsMonitoringService._serialize_message(
            _RawMessage(b'{"api_key": "m8f_secret.value.long"}'), 7
        )

        assert result["truncated"] is True
        assert "m8f_" not in result["payload"]

    def test_redacts_non_string_and_nested_values_under_credential_names(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)
        body = json.dumps(
            {"token": 12345, "api_keys": ["k1"], "data": [{"credentials": {"user": "u", "pw": "p"}}], "note": "keep"}
        ).encode()

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert json.loads(result["payload"]) == {
            "token": "[redacted]",
            "api_keys": "[redacted]",
            "data": [{"credentials": "[redacted]"}],
            "note": "keep",
        }

    def test_redacts_an_m8flow_api_key_under_an_unrelated_name(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)

        result = NatsMonitoringService._serialize_message(_RawMessage(b'{"note": "use m8f_ab12.Se-cr_3t now"}'), 7)

        assert json.loads(result["payload"]) == {"note": "use [redacted] now"}

    def test_malformed_json_redacts_non_string_values_and_hides_an_unbounded_one(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)
        body = b'{"token": 12345, "id": "e1", "credentials": {"pw": "p"}, "x": '

        result = NatsMonitoringService._serialize_message(_RawMessage(body), 7)

        assert result["payload"] == '{"token": "[redacted]", "id": "e1", "credentials": "[redacted]"'

    def test_json_that_cannot_round_trip_still_serializes(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 1_000_000)
        deep = b'{"a":' * 5000 + b'{"api_key": "s"}' + b"}" * 5000

        assert '"api_key": "[redacted]"' in NatsMonitoringService._serialize_message(_RawMessage(deep), 7)["payload"]
        lone = NatsMonitoringService._serialize_message(_RawMessage(b'{"x": "\\ud800", "token": "s"}'), 7)
        assert json.loads(lone["payload"]) == {"x": "?", "token": "[redacted]"}

    def test_stringifies_headers(self, monkeypatch):
        monkeypatch.setattr(module, "nats_message_preview_max_bytes", lambda: 4096)

        result = NatsMonitoringService._serialize_message(
            _RawMessage(b"{}", {"Nats-Msg-Id": "abc"}), 7
        )

        assert result["headers"] == {"Nats-Msg-Id": "abc"}
