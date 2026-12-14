# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""External-form notification worker.

Consumes external_form.requests_created events from the M8FLOW_NOTIFICATIONS
JetStream stream and emails each recipient their secure link. A periodic sweep
re-checks the tracking table for pending requests whose event was missed, so
delivery is reliable even when a publish failed or this worker was down.

All authoritative state lives in the m8flow_external_form_requests table; events
are only pointers. The atomic claim inside ExternalFormNotificationService.notify
guarantees the same request never produces duplicate emails, so messages are
always ACKed — failures are recorded on the row and retried by the sweep instead
of through NATS redelivery.
"""
import asyncio
import functools
import json
import logging
import os
import signal
import sys
import time
from typing import Any

from dotenv import load_dotenv
from nats.aio.client import Client as NATS
from nats.errors import ConnectionClosedError, NoServersError
from nats.js.errors import NotFoundError

load_dotenv()

logging.basicConfig(
    level=os.getenv("M8FLOW_BACKEND_LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("m8flow.nats.notification_worker")

try:
    from m8flow_telemetry.bootstrap import setup
    from m8flow_telemetry.metrics import (
        record_nats_processing,
        set_nats_consumer_lag,
        set_nats_consumer_redelivered,
    )

    setup("m8flow-nats-notification-worker")
except ImportError:  # pragma: no cover
    record_nats_processing = None
    set_nats_consumer_lag = None
    set_nats_consumer_redelivered = None

# Optional: without NATS the worker runs only its database sweep (see main()).
NATS_URL      = os.environ.get("M8FLOW_NATS_URL", "")
STREAM_NAME   = os.getenv("M8FLOW_NATS_NOTIFICATIONS_STREAM_NAME", "M8FLOW_NOTIFICATIONS")
SUBJECT       = os.getenv("M8FLOW_NATS_NOTIFICATIONS_SUBJECT", "m8flow.notifications.>")
DURABLE_NAME  = os.getenv("M8FLOW_NATS_NOTIFICATIONS_DURABLE_NAME", "m8flow-notification-worker")
FETCH_BATCH   = int(os.getenv("M8FLOW_NATS_FETCH_BATCH", "10"))
FETCH_TIMEOUT = float(os.getenv("M8FLOW_NATS_FETCH_TIMEOUT", "2.0"))
MAX_RECONNECTS = int(os.getenv("M8FLOW_NATS_MAX_RECONNECTS", "-1"))

# notify() reports these instead of raising: nothing reached the recipient, so the event is
# a failure in the audit trail even though no exception escaped. Every other
# result is not: "sent:unrecorded" did go out, and skipped:task_closed / not_claimable /
# unknown_request are emails rightly not sent.
_UNDELIVERED_RESULTS = ("failed:", "skipped:smtp_unconfigured", "skipped:unsafe_url")
# "sent" and "sent:unrecorded": the email went out.
_SENT_RESULT = "sent"


def _audit_email(
    tenant_id: str,
    batch_id: str,
    request_id: int,
    result: str,
    *,
    stream_seq: int | None = None,
    process_instance_id: int | None = None,
) -> None:
    """One audit row per email attempt, so the NATS Tenants email counts match what was
    actually sent -- on the event fast path and on the sweep (retries, revivals, resends).

    Keyed ``<batch_id>:<request_id>``: a NATS redelivery of the same event updates its row,
    while every sweep pass gets a fresh batch id. A deliberate skip (task closed, already
    claimed, unknown row) attempted no email, so it records nothing."""
    from m8flow_backend.models.nats_event_audit import NatsEventOutcome

    if result.startswith(_UNDELIVERED_RESULTS):
        outcome, error = NatsEventOutcome.transient_error.value, result
    elif result.startswith(_SENT_RESULT):
        outcome, error = NatsEventOutcome.instantiated.value, None
    else:
        return
    _record_audit(
        tenant_id=tenant_id,
        event_id=f"{batch_id}:{request_id}",
        outcome=outcome,
        error_message=error,
        stream_seq=stream_seq,
        process_instance_id=process_instance_id,
    )

running = True

flask_app = None


def _notify_one(tenant_id: str, request_id: int) -> str:
    """Claim and email one request with the row's tenant set.

    Runs synchronously (called via asyncio.to_thread). One session is bound as
    ``g.db_session`` for the call -- a request context (without request hooks) is what
    makes ``db.session`` resolve to it -- and committed or rolled back here."""
    from flask import g

    from m8flow_backend.auth.tenant_context import set_context_tenant_id, reset_context_tenant_id
    from m8flow_backend.db import get_session_factory
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    with flask_app.test_request_context("/internal/nats/notify"):
        session = get_session_factory()()
        g.db_session = session
        token = set_context_tenant_id(tenant_id)
        try:
            result = ExternalFormNotificationService.notify(request_id)
            session.commit()
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            reset_context_tenant_id(token)
            session.close()


def _in_tenant_context(tenant_id: str, work):
    """Run `work()` inside an app context with `tenant_id` active, rolling back on error.

    Same contract as _notify_one but for whole-tenant operations, so a tenant's SMTP
    secrets are resolved once per sweep instead of once per request."""
    from m8flow_backend.db import db
    from m8flow_backend.auth.tenant_context import set_context_tenant_id, reset_context_tenant_id

    with flask_app.app_context():
        token = set_context_tenant_id(tenant_id)
        try:
            return work()
        except Exception:
            db.session.rollback()
            raise
        finally:
            reset_context_tenant_id(token)


def _revive_reconfigured_tenants() -> None:
    """Bring parked requests back once a tenant has configured its SMTP settings.

    Requests parked as smtp_unconfigured are invisible to sweep_candidates by design, so
    without this pass they would stay stuck even after an admin fixes the configuration."""
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    with flask_app.app_context():
        tenant_ids = ExternalFormNotificationService.tenants_with_parked_requests()

    for tenant_id in tenant_ids:
        try:

            def revive_if_configured() -> int:
                if not ExternalFormNotificationService.smtp_readiness()["ok"]:
                    return 0
                return ExternalFormNotificationService.revive_smtp_unconfigured(tenant_id=tenant_id)

            revived = _in_tenant_context(tenant_id, revive_if_configured)
            if revived:
                logger.info(
                    "Sweep revived %s parked request(s) for tenant=%s now that SMTP is configured.",
                    revived,
                    tenant_id,
                )
        except Exception:
            logger.exception("Sweep revive check failed for tenant=%s", tenant_id)


def _run_sweep() -> None:
    """One sweep pass: find requests still owed an email and send them.

    sweep_candidates runs cross-tenant (the tracking table is not tenant-row-locked);
    each send then runs under the owning row's tenant context. The atomic claim makes
    racing the event fast-path harmless.

    Candidates are grouped by tenant so SMTP configuration is checked once per tenant.
    An unconfigured tenant parks all of its candidates in one statement and logs once,
    instead of decrypting secrets and warning per row on every interval forever."""
    from m8flow_backend.services.external_form_notification_service import ExternalFormNotificationService

    _revive_reconfigured_tenants()

    with flask_app.app_context():
        candidates = ExternalFormNotificationService.sweep_candidates()

    if not candidates:
        return

    by_tenant: dict[str, list[int]] = {}
    for request_id, tenant_id in candidates:
        by_tenant.setdefault(tenant_id, []).append(request_id)

    logger.info("Sweep found %s request(s) owed an email across %s tenant(s).", len(candidates), len(by_tenant))
    # Audit key prefix for this pass; each pass's attempts are new rows (see _audit_email).
    batch_id = f"sweep-{time.time_ns()}"
    for tenant_id, request_ids in by_tenant.items():
        try:
            readiness = _in_tenant_context(tenant_id, ExternalFormNotificationService.smtp_readiness)
        except Exception:
            logger.exception("Sweep could not read SMTP configuration for tenant=%s", tenant_id)
            continue

        if not readiness["ok"]:
            try:
                parked = _in_tenant_context(
                    tenant_id,
                    functools.partial(
                        ExternalFormNotificationService.mark_smtp_unconfigured,
                        request_ids,
                        readiness["reason"],
                    ),
                )
            except Exception:
                logger.exception("Sweep could not park requests for tenant=%s", tenant_id)
                continue
            # Only rows actually parked: one claimed by the fast path meanwhile was not failed here.
            for request_id in parked:
                _audit_email(tenant_id, batch_id, request_id, "skipped:smtp_unconfigured")
            logger.error(
                "Sweep: tenant=%s cannot send external form emails; parked %s request(s) as"
                " smtp_unconfigured and stopped retrying them. %s"
                " Fix this under Setup > Configuration variables > Configure NATS to resume delivery.",
                tenant_id,
                len(parked),
                readiness["reason"],
            )
            continue

        for request_id in request_ids:
            try:
                result = _notify_one(tenant_id, request_id)
                logger.info("Sweep notify request=%s: %s", request_id, result)
            except Exception as e:
                result = f"failed:{e}"
                logger.exception("Sweep notify failed for request=%s (tenant=%s)", request_id, tenant_id)
            _audit_email(tenant_id, batch_id, request_id, result)


async def sweep_loop() -> None:
    from m8flow_backend.config import notification_sweep_interval_seconds

    interval = notification_sweep_interval_seconds()
    logger.info("Sweep loop started (every %ss).", interval)
    while running:
        try:
            await asyncio.to_thread(_run_sweep)
        except Exception:
            logger.exception("Sweep pass failed; retrying on next interval.")
        try:
            await asyncio.to_thread(_prune_audit)
        except Exception:
            logger.exception("Audit prune failed; retrying on next interval.")
        await asyncio.sleep(interval)


def _record_audit(**fields: Any) -> None:
    """Write one audit row for a notification message outcome.

    Never raises: recording what happened must not change what happens.
    """
    from m8flow_backend.models.nats_event_audit import NatsEventWorker
    from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

    try:
        with flask_app.app_context():
            NatsEventAuditService.record_outcome(
                worker=NatsEventWorker.notification_worker.value, **fields
            )
    except Exception:
        logger.exception("Failed to record NATS audit row (message handling unaffected).")


def _prune_audit() -> None:
    """Drop audit rows past the retention window. Runs on the existing sweep cadence."""
    from m8flow_backend.config import nats_audit_retention_days
    from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

    with flask_app.app_context():
        NatsEventAuditService.prune(nats_audit_retention_days())


def _extract_tenant_slug_from_subject(subject: str) -> str | None:
    """Expected format: m8flow.notifications.<tenant_slug>.external-form"""
    parts = subject.split(".")
    if len(parts) == 4 and parts[0] == "m8flow" and parts[1] == "notifications" and parts[3] == "external-form":
        return parts[2] or None
    return None


async def process_message(msg: Any) -> None:
    """Email every recipient referenced by one requests_created event.

    Always ACKs: a send failure is recorded on the tracking row (status=failed) and
    retried by the sweep, which avoids NATS redelivery storms and keeps the claim
    column the single dedup authority."""
    from m8flow_backend.models.nats_event_audit import NatsEventOutcome

    stream_seq = None
    try:
        stream_seq = msg.metadata.sequence.stream
    except Exception:
        logger.debug("NATS message has no stream sequence metadata", exc_info=True)

    try:
        try:
            data = json.loads(msg.data.decode("utf-8"))
        except Exception as e:
            logger.error("Failed to parse message data: %s", e)
            await asyncio.to_thread(
                _record_audit,
                tenant_id=None,
                event_id=None,
                outcome=NatsEventOutcome.invalid_payload.value,
                error_message=f"could not parse message body: {e}",
                stream_seq=stream_seq,
            )
            return

        # Notification events carry no publisher-generated id, so the message is keyed by
        # the instance/task it refers to — the same identity the deterministic Nats-Msg-Id
        # is built from on the publish side.
        # Until the message passes the checks below, that key and the tenant are only the
        # sender's claims, so rejections are insert_only: they never rewrite an existing row.
        event_id = (
            f"extform-{data.get('process_instance_id')}-{data.get('task_guid')}"
            if data.get("process_instance_id")
            else None
        )

        subject_slug = _extract_tenant_slug_from_subject(msg.subject)
        if not subject_slug:
            logger.error("Unexpected subject format, discarding: %s", msg.subject)
            await asyncio.to_thread(
                _record_audit,
                tenant_id=data.get("tenant_id"),
                event_id=event_id,
                outcome=NatsEventOutcome.invalid_payload.value,
                error_message=f"unexpected subject format: {msg.subject}",
                stream_seq=stream_seq,
                insert_only=True,
            )
            return

        payload_slug = data.get("tenant_slug")
        if payload_slug and payload_slug != subject_slug:
            logger.error(
                "Tenant slug mismatch (subject '%s' != payload '%s'), discarding.", subject_slug, payload_slug
            )
            await asyncio.to_thread(
                _record_audit,
                tenant_id=data.get("tenant_id"),
                event_id=event_id,
                outcome=NatsEventOutcome.tenant_mismatch.value,
                error_message=f"subject slug '{subject_slug}' != payload slug '{payload_slug}'",
                stream_seq=stream_seq,
                insert_only=True,
            )
            return

        tenant_id = data.get("tenant_id")
        request_ids = data.get("request_ids")
        # An unsigned legacy message carries reference_ids instead. It is discarded here, and the
        # sweep emails its rows after the grace period.
        ids_ok = isinstance(request_ids, list) and request_ids and all(type(i) is int for i in request_ids)
        if not tenant_id or not ids_ok:
            logger.error("Event missing tenant_id or integer request_ids, discarding.")
            await asyncio.to_thread(
                _record_audit,
                tenant_id=tenant_id,
                event_id=event_id,
                outcome=NatsEventOutcome.invalid_payload.value,
                error_message="event missing tenant_id or integer request_ids",
                stream_seq=stream_seq,
                insert_only=True,
            )
            return

        failures: list[str] = []
        # Timed from here, not from the top of the function: trigger_event_consumer.py's own convention
        # is to time only real processing, not the pre-processing validation failures
        # already returned above (each of which skips record_nats_processing entirely).
        started = time.perf_counter()
        for request_id in request_ids:
            try:
                result = await asyncio.to_thread(_notify_one, tenant_id, request_id)
                logger.info(
                    "Notify request=%s (instance=%s): %s",
                    request_id,
                    data.get("process_instance_id"),
                    result,
                )
            except Exception as e:
                result = f"failed:{e}"
                logger.exception(
                    "Notify failed for request=%s (tenant=%s); the sweep will retry.",
                    request_id,
                    tenant_id,
                )
            if result.startswith(_UNDELIVERED_RESULTS):
                failures.append(f"{request_id}: {result}")
            # One row per recipient, so a partial failure shows exactly which email failed.
            await asyncio.to_thread(
                _audit_email,
                tenant_id,
                event_id or f"nats-{stream_seq}",
                request_id,
                result,
                stream_seq=stream_seq,
                process_instance_id=data.get("process_instance_id"),
            )

        outcome = (
            NatsEventOutcome.transient_error.value
            if failures
            else NatsEventOutcome.instantiated.value
        )
        if record_nats_processing is not None:
            record_nats_processing(
                tenant_id,
                duration_ms=(time.perf_counter() - started) * 1000,
                failed=bool(failures),
                outcome=outcome,
            )
    finally:
        await msg.ack()


async def main() -> None:
    global flask_app

    logger.info("Initializing M8Flow core application context...")
    from m8flow_backend.app import app as asgi_app
    # asgi_app may be the Flask app itself, or a WSGI/ASGI middleware stack
    # wrapping it (each layer exposing the next via `.app`) — unwrap until we
    # reach an object with app_context() instead of assuming a fixed depth.
    flask_app = asgi_app
    while not hasattr(flask_app, "app_context"):
        flask_app = flask_app.app

    from m8flow_backend.config import nats_enabled

    if not nats_enabled():
        # The sweep reads only the database, so it delivers external-form emails without
        # NATS; idling here left every request pending forever.
        logger.warning("M8FLOW_NATS_ENABLED is not true: running the email sweep without NATS.")
        await sweep_loop()
        return

    logger.info("Starting M8Flow notification worker...")
    nc = NATS()

    async def disconnected_cb():
        logger.warning("Disconnected from NATS")

    async def reconnected_cb():
        logger.info(f"Reconnected to NATS at {nc.connected_url.netloc}")

    async def error_cb(e):
        logger.error(f"NATS connection error: {e}")

    try:
        await nc.connect(
            NATS_URL,
            reconnected_cb=reconnected_cb,
            disconnected_cb=disconnected_cb,
            error_cb=error_cb,
            max_reconnect_attempts=MAX_RECONNECTS,
        )
    except (NoServersError, ConnectionError) as e:
        logger.error(f"Failed to connect to NATS: {e}")
        sys.exit(1)

    js = nc.jetstream()

    try:
        await js.stream_info(STREAM_NAME)
        logger.info(f"Stream '{STREAM_NAME}' already exists.")
    except NotFoundError:
        logger.info(f"Stream '{STREAM_NAME}' not found. Creating with subject '{SUBJECT}'...")
        await js.add_stream(name=STREAM_NAME, subjects=[SUBJECT])
        logger.info(f"Stream '{STREAM_NAME}' created.")

    logger.info(f"Subscribing to {SUBJECT} (durable: {DURABLE_NAME})")
    try:
        sub = await js.pull_subscribe(SUBJECT, DURABLE_NAME, stream=STREAM_NAME)
    except Exception as e:
        logger.error(f"Failed to create pull subscription: {e}")
        await nc.close()
        sys.exit(1)

    sweep_task = asyncio.create_task(sweep_loop())

    async def _report_consumer_lag() -> None:
        if set_nats_consumer_lag is None:
            return
        try:
            info = await sub.consumer_info()
            set_nats_consumer_lag(getattr(info, "num_pending", 0))
            # "or 0": getattr's default only substitutes when the attribute is missing,
            # not when the dataclass has it explicitly set to None.
            if set_nats_consumer_redelivered is not None:
                set_nats_consumer_redelivered(getattr(info, "num_redelivered", 0) or 0)
        except Exception:
            logger.debug("Failed to read NATS consumer info for metrics", exc_info=True)

    logger.info("Notification worker loop started.")
    while running:
        try:
            msgs = await sub.fetch(batch=FETCH_BATCH, timeout=FETCH_TIMEOUT)
            for msg in msgs:
                await process_message(msg)
            # Report current lag every iteration, not just on idle timeout — under
            # sustained backlog, fetch never times out, so a timeout-only update would
            # leave the gauge stale exactly when the backlog is worst. Mirrors trigger_event_consumer.py.
            await _report_consumer_lag()
        except asyncio.TimeoutError:
            # No messages within the fetch window — normal idle poll.
            await _report_consumer_lag()
        except ConnectionClosedError:
            logger.warning("NATS connection closed, exiting loop.")
            break
        except Exception as e:
            logger.exception("Unexpected error in worker loop: %s", e)
            await asyncio.sleep(1)

    logger.info("Closing connections...")
    sweep_task.cancel()
    try:
        await sweep_task
    except asyncio.CancelledError:
        # Expected: we just cancelled the sweep task.
        pass
    await nc.close()
    logger.info("Notification worker shutdown complete.")


def handle_shutdown(sig, frame) -> None:
    global running
    logger.info("Shutdown signal received, gracefully stopping...")
    running = False


if __name__ == "__main__":
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Ctrl-C: exit quietly; shutdown already handled.
        pass
