# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations
import asyncio
import contextlib
import json
import logging
import time
import uuid
from m8flow_backend.config import nats_notifications_stream_name
from m8flow_backend.config import nats_notifications_subject
from m8flow_backend.config import nats_url
from m8flow_backend.errors import ApiError
from m8flow_backend.services.nats_token_service import AuthenticatedKey, NatsTokenService

try:
    from m8flow_telemetry.nats_propagate import inject_trace_context, start_nats_publish_span
except ImportError:  # pragma: no cover
    inject_trace_context = None
    start_nats_publish_span = None

logger = logging.getLogger("m8flow.nats.service")

try:
    from nats.aio.client import Client as NATS
    from nats.js.errors import NotFoundError
except ModuleNotFoundError:  # pragma: no cover - environment-dependent optional dependency
    NATS = None

    class NotFoundError(Exception):
        """Fallback error type when nats-py is unavailable."""

        pass

class NatsService:
    @staticmethod
    async def _publish(
        tenant_id: str,
        tenant_slug: str,
        process_identifier: str,
        payload: dict,
        api_key_id: str,
        stream_name: str | None = None,
        reply_timeout: float = 30.0,
        event_id: str | None = None,
        business_key: str | None = None,
    ) -> dict:
        if NATS is None:
            raise ApiError(
                error_code="nats_dependency_missing",
                message="NATS support is not available because the 'nats-py' dependency is not installed.",
                status_code=503,
            )

        subject = f"m8flow.events.{tenant_slug}.trigger"
        # Normally supplied by publish_event, which records the event as queued before the
        # message exists; generated here only for direct callers of _publish.
        event_id = event_id or str(uuid.uuid4())
        reply_to = f"_INBOX.m8flow.{event_id}"

        # Built and signed before connecting: signing refuses an unset or published salt,
        # and must not leave a connection open when it does.
        event_data = {
            "id": event_id,
            "subject": subject,
            "tenant_id": tenant_id,
            "tenant_slug": tenant_slug,
            "process_identifier": process_identifier,
            "api_key_id": api_key_id,
            "payload": payload,
            "reply_to": reply_to,
            # Signed with the rest, so the consumer can refuse a replayed copy.
            "issued_at": int(time.time()),
        }
        if business_key is not None:
            event_data["business_key"] = business_key
        # The raw key was authenticated at the HTTP edge and never enters the broker; the
        # consumer trusts this event because of the signature.
        event_data["signature"] = NatsTokenService.sign_trigger(event_data)

        nc = NATS()
        try:
            await nc.connect(nats_url(), connect_timeout=5)
        except Exception as e:
            logger.error("nats_service: failed to connect to NATS at %s: %s", nats_url(), str(e))
            raise ApiError(
                error_code="nats_connection_error",
                message=f"Could not connect to NATS server: {str(e)}",
                status_code=503
            )

        js = nc.jetstream()
        reply_future: asyncio.Future = asyncio.get_event_loop().create_future()

        # Subscribe to the inbox before publishing so we don't miss the reply
        async def _on_reply(msg: any) -> None:
            if not reply_future.done():
                reply_future.set_result(msg.data)

        inbox_sub = await nc.subscribe(reply_to, cb=_on_reply)

        try:
            publish_ctx = (
                start_nats_publish_span(subject, tenant_id=tenant_id)
                if start_nats_publish_span
                else contextlib.nullcontext()
            )

            with publish_ctx:
                headers = inject_trace_context(
                    {
                        "Nats-Msg-Id": event_id,
                        "tenant_slug": tenant_slug,
                        "stream_name": stream_name or "",
                    }
                ) if inject_trace_context else {
                    "Nats-Msg-Id": event_id,
                    "tenant_slug": tenant_slug,
                    "stream_name": stream_name or "",
                }
                ack = await js.publish(
                    subject,
                    json.dumps(event_data).encode("utf-8"),
                    headers=headers,
                )
            logger.info("Published to NATS: subject=%s stream=%s seq=%s", subject, ack.stream, ack.seq)

            try:
                raw_reply = await asyncio.wait_for(reply_future, timeout=reply_timeout)
                instance_details = json.loads(raw_reply.decode("utf-8"))
                logger.info("Received process instance reply for event_id=%s", event_id)
            except asyncio.TimeoutError:
                logger.warning("No reply received within %ss for event_id=%s", reply_timeout, event_id)
                instance_details = None

            return {**event_data, "process_instance": instance_details}

        except NotFoundError:
            logger.error("Stream '%s' does not exist.", stream_name)
            raise
        except Exception as e:
            logger.error("NATS publish failed: %s", e)
            raise
        finally:
            await inbox_sub.unsubscribe()
            await nc.close()




    @staticmethod
    async def _publish_notification(tenant_slug: str, payload: dict) -> None:
        """Fire-and-forget publish of an internal notification event.

        Unlike trigger events there is no signature and no reply inbox: the producer is
        the backend itself and the payload is only a pointer — the worker re-reads all
        authoritative state from the database. Nats-Msg-Id is deterministic per
        (tenant, instance, task) so JetStream's dedup window absorbs rapid repeat
        publishes from back-to-back save() calls."""
        if NATS is None:
            raise ApiError(
                error_code="nats_dependency_missing",
                message="NATS support is not available because the 'nats-py' dependency is not installed.",
                status_code=503,
            )

        nc = NATS()
        await nc.connect(nats_url(), connect_timeout=5)
        try:
            js = nc.jetstream()
            stream_name = nats_notifications_stream_name()
            try:
                await js.stream_info(stream_name)
            except NotFoundError:
                logger.info(
                    "nats_service: creating notifications stream '%s' (subject '%s')",
                    stream_name,
                    nats_notifications_subject(),
                )
                await js.add_stream(name=stream_name, subjects=[nats_notifications_subject()])

            subject = f"m8flow.notifications.{tenant_slug}.external-form"
            message_id = f"extform-{tenant_slug}-{payload.get('process_instance_id')}-{payload.get('task_guid')}"
            publish_ctx = (
                start_nats_publish_span(subject, tenant_id=payload.get("tenant_id"))
                if start_nats_publish_span
                else contextlib.nullcontext()
            )
            with publish_ctx:
                headers = (
                    inject_trace_context({"Nats-Msg-Id": message_id, "tenant_slug": tenant_slug})
                    if inject_trace_context
                    else {"Nats-Msg-Id": message_id, "tenant_slug": tenant_slug}
                )
                ack = await js.publish(
                    subject,
                    json.dumps(payload).encode("utf-8"),
                    headers=headers,
                )
            logger.info(
                "Published notification to NATS: subject=%s stream=%s seq=%s", subject, ack.stream, ack.seq
            )
        finally:
            await nc.close()

    @classmethod
    def publish_notification(cls, tenant_slug: str, payload: dict) -> None:
        """Synchronous wrapper to publish a notification event to NATS."""
        cls._run_coroutine(cls._publish_notification(tenant_slug, payload))

    @classmethod
    def publish_event(
        cls,
        authenticated: AuthenticatedKey,
        tenant_slug: str,
        process_identifier: str,
        payload: dict,
        stream_name: str | None = None,
        business_key: str | None = None,
    ) -> dict:
        """Synchronous wrapper to publish event to NATS.

        Tenant, owner and key id all come from the key the caller authenticated, so no
        caller can name who owns the process. The owner only labels the audit
        rows; the consumer starts the process as the key's owner.
        """
        tenant_id = authenticated.tenant_id
        username = authenticated.created_by
        from m8flow_backend.models.nats_event_audit import NatsEventOutcome
        from m8flow_backend.services.nats_event_audit_service import NatsEventAuditService

        # Recorded as queued BEFORE publishing: _publish then blocks waiting for the
        # consumer, which may already have written the terminal outcome by then.
        event_id = str(uuid.uuid4())
        NatsEventAuditService.record_queued(
            tenant_id=tenant_id,
            event_id=event_id,
            process_identifier=process_identifier,
            username=username,
        )
        coro = NatsService._publish(
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            process_identifier=process_identifier,
            payload=payload,
            api_key_id=authenticated.key_id,
            stream_name=stream_name,
            event_id=event_id,
            business_key=business_key,
        )
        try:
            return cls._run_coroutine(coro)
        except Exception as e:
            # Never reached the stream, so no consumer will resolve the queued row; close it
            # out here or it would inflate the backlog forever.
            NatsEventAuditService.record_outcome(
                tenant_id=tenant_id,
                event_id=event_id,
                outcome=NatsEventOutcome.transient_error.value,
                error_message=f"publish failed: {e}",
                process_identifier=process_identifier,
                username=username,
            )
            raise

    @staticmethod
    def _run_coroutine(coro):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        if loop.is_running():
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor() as executor:
                return executor.submit(asyncio.run, coro).result()

        return loop.run_until_complete(coro)

