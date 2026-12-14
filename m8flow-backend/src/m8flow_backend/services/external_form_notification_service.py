# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import html
import logging
import time
from datetime import datetime
from datetime import timezone
from typing import Any
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update as sa_update

from m8flow_backend.db import db

from m8flow_backend.config import external_form_link_ttl_seconds
from m8flow_backend.config import notification_max_attempts
from m8flow_backend.config import notification_sweep_grace_seconds
from m8flow_backend.models.external_form_request import ExternalFormRequestModel
from m8flow_backend.models.external_form_request import ExternalFormRequestStatus
from m8flow_backend.models.external_form_request import truncate_last_error
from m8flow_backend.services.external_form_service import SEND_LEASE_SECONDS
from m8flow_backend.services.smtp_client import send_smtp_message
from m8flow_core.models.work_item import WorkItemModel

LOGGER = logging.getLogger("m8flow.external_forms.notification")

# Statuses a notification claim may transition from. Deliberately narrower than
# ACTIONABLE_STATUSES: 'notified' is excluded so a claim can never double-send.
CLAIMABLE_STATUSES = (
    ExternalFormRequestStatus.pending,
    ExternalFormRequestStatus.failed,
)

# TODO: once the designer has a Resend button for external-form links, remove this
# automatic re-send (the 'sending' branch of _claimable) and leave crashed sends to an admin
# resend, which already accepts a 'sending' row past the lease.

# Tries to record a send SMTP already accepted, a second apart then two, before giving up.
MARK_SENT_ATTEMPTS = 3


def _claimable(now: int):
    """Rows a worker may (re)claim for sending: never claimed or released after a failed
    send, or stuck in 'sending' past the lease. Shared by claim, the sweep and parking so
    the three never disagree about which rows are owed an email."""
    return or_(
        and_(
            ExternalFormRequestModel.notified_at_in_seconds.is_(None),
            ExternalFormRequestModel.status.in_(CLAIMABLE_STATUSES),
        ),
        and_(
            ExternalFormRequestModel.status == ExternalFormRequestStatus.sending,
            ExternalFormRequestModel.notified_at_in_seconds < now - SEND_LEASE_SECONDS,
        ),
    )

# SMTP is configured per tenant, never in global env. Each key is read from the
# recipient tenant's configuration variable of that name (sensitive ones live in
# the secret provider, Vault when enabled), falling back to a plain tenant secret
# of the same name for tenants set up before configuration variables. Host and
# from_email are required; the rest are optional.
#
# The NATS notification worker uses its OWN, NATS_-prefixed secrets so they stay
# independent of the plain SMTP_* secrets that the BPMN smtp/SendHTMLEmail connector
# reads. This lets the two email paths be configured separately.
SMTP_SECRET_KEYS = {
    "host": "NATS_SMTP_HOST",
    "port": "NATS_SMTP_PORT",
    "username": "NATS_SMTP_USERNAME",
    "password": "NATS_SMTP_PASSWORD",
    "from_email": "NATS_SMTP_FROM_EMAIL",
    "starttls": "NATS_SMTP_STARTTLS",
    "ssl": "NATS_SMTP_SSL",
}

# The minimum needed to send at all; resolve_smtp_settings() returns None without both.
# This must stay exactly the pair that function requires, or the status API would report
# "configured" for a tenant that still cannot send.
REQUIRED_SMTP_SECRET_KEYS = (SMTP_SECRET_KEYS["host"], SMTP_SECRET_KEYS["from_email"])
OPTIONAL_SMTP_SECRET_KEYS = tuple(key for key in SMTP_SECRET_KEYS.values() if key not in REQUIRED_SMTP_SECRET_KEYS)

_TRUTHY = {"1", "true", "yes", "on"}


def _is_truthy(value: str | None) -> bool:
    """Lenient boolean for tenant-set SMTP flags (true/1/yes/on, case-insensitive)."""
    return (value or "").strip().lower() in _TRUTHY


class ExternalFormNotificationService:
    """Email delivery for external-form secure links.

    The tracking row is the source of truth: a request is emailed exactly when an
    atomic claim flips it to 'sending' and stamps notified_at_in_seconds, and mark_sent()
    flips it to 'notified' once SMTP accepts the message. A failed SMTP attempt reverts
    to 'failed' with notified_at cleared, so the periodic sweep retries it; a claim older
    than SEND_LEASE_SECONDS is a dead worker's and the sweep reclaims it. A failed
    *resume* keeps notified_at set and is never re-emailed. Callers must hold a Flask app
    context with the row's tenant set."""

    @classmethod
    def claim(cls, request_id: int) -> bool:
        """Atomically claim a request for email delivery; True when this caller owns it.
        The row stays 'sending' until mark_sent(), so a crash mid-send is recoverable."""
        now = int(time.time())
        result = db.session.execute(
            sa_update(ExternalFormRequestModel)
            .where(ExternalFormRequestModel.id == request_id, _claimable(now))
            .values(
                status=ExternalFormRequestStatus.sending,
                notified_at_in_seconds=now,
                # The link's lifetime starts when it is sent, not when the row was created: a
                # request parked or failing past its TTL would otherwise expire unread.
                expires_at_in_seconds=now + external_form_link_ttl_seconds(),
                attempts=ExternalFormRequestModel.attempts + 1,
                updated_at=datetime.fromtimestamp(now, timezone.utc),
                # Clear any prior diagnosis; it describes an attempt that is now superseded.
                last_error=None,
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        return result.rowcount == 1

    @classmethod
    def mark_sent(cls, request_id: int) -> None:
        """Record a completed send. The status guard leaves alone a row that was submitted
        or re-issued while its email was in flight."""
        now = int(time.time())
        db.session.execute(
            sa_update(ExternalFormRequestModel)
            .where(
                ExternalFormRequestModel.id == request_id,
                ExternalFormRequestModel.status == ExternalFormRequestStatus.sending,
            )
            .values(
                status=ExternalFormRequestStatus.notified,
                updated_at=datetime.fromtimestamp(now, timezone.utc),
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()

    @classmethod
    def _record_sent(cls, request_id: int) -> bool:
        """mark_sent() for an email SMTP has already accepted; True once it is recorded.

        Retried, because a row left 'sending' is re-sent by the sweep after the lease. When
        recording still fails the outcome is at-least-once by choice: SMTP cannot be rolled
        back, and no other marker could be written while the database is failing, so the
        sweep may email the same, still-valid link again rather than lose the email."""
        for attempt in range(1, MARK_SENT_ATTEMPTS + 1):
            try:
                cls.mark_sent(request_id)
                return True
            except Exception:
                db.session.rollback()
                LOGGER.warning(
                    "external-form-notify: could not record the send of request id=%s (attempt %s/%s)",
                    request_id,
                    attempt,
                    MARK_SENT_ATTEMPTS,
                    exc_info=True,
                )
                if attempt < MARK_SENT_ATTEMPTS:
                    time.sleep(attempt)
        LOGGER.error(
            "external-form-notify: the email for request id=%s was sent but could not be recorded."
            " It stays 'sending'; after %ss the sweep may email the same link again.",
            request_id,
            SEND_LEASE_SECONDS,
        )
        return False

    @classmethod
    def release_failed(cls, request_id: int, error_message: str) -> None:
        """Revert a claim after a send failure so the sweep can retry. The status guard
        avoids clobbering a row the recipient managed to submit in the meantime."""
        now = int(time.time())
        db.session.execute(
            sa_update(ExternalFormRequestModel)
            .where(
                ExternalFormRequestModel.id == request_id,
                ExternalFormRequestModel.status == ExternalFormRequestStatus.sending,
            )
            .values(
                status=ExternalFormRequestStatus.failed,
                notified_at_in_seconds=None,
                updated_at=datetime.fromtimestamp(now, timezone.utc),
                last_error=truncate_last_error(error_message),
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        LOGGER.warning(
            "external-form-notify: send failed for reference row id=%s (left retryable): %s",
            request_id,
            error_message,
        )

    @staticmethod
    def build_secure_link(row: ExternalFormRequestModel) -> str:
        """The recipient's secure link: the task's own externalFormUrl (set per-task in
        the modeler) with ref=<reference_id> appended, preserving any query
        params it already carries."""
        scheme, netloc, path, query, fragment = urlsplit(row.external_form_url)
        query_params = parse_qsl(query, keep_blank_values=True)
        query_params.append(("ref", row.reference_id))
        return urlunsplit((scheme, netloc, path, urlencode(query_params), fragment))

    @classmethod
    def render_email(cls, row: ExternalFormRequestModel, work_item: WorkItemModel | None) -> tuple[str, str, str]:
        """Return (subject, text_body, html_body) for one recipient."""
        task_label = None
        process_label = None
        if work_item is not None:
            task_label = getattr(work_item, "task_title", None) or getattr(work_item, "task_name", None)
            process_label = getattr(work_item, "process_model_display_name", None)

        subject = "Action required: " + (task_label or "a task needs your input")
        if process_label:
            subject += f" — {process_label}"

        user_details = row.user_details or {}
        recipient_name = user_details.get("display_name") or user_details.get("username") or row.email
        link = cls.build_secure_link(row)

        context_sentence = "A workflow task is waiting for your input"
        if task_label and process_label:
            context_sentence = f'The task "{task_label}" in "{process_label}" is waiting for your input'
        elif task_label:
            context_sentence = f'The task "{task_label}" is waiting for your input'

        expiry_sentence = ""
        if row.expires_at_in_seconds:
            expires_on = datetime.fromtimestamp(row.expires_at_in_seconds, tz=timezone.utc)
            expiry_sentence = f"This link expires on {expires_on.strftime('%B %d, %Y at %H:%M UTC')}. "

        text_body = (
            f"Hello {recipient_name},\n\n"
            f"{context_sentence}.\n\n"
            f"Open the form: {link}\n\n"
            f"{expiry_sentence}This link is unique to you — please don't forward it.\n"
        )
        # Name, task/process labels, and URL are modeler- or identity-controlled —
        # escape them so they can't inject markup into the HTML part.
        safe_name = html.escape(str(recipient_name), quote=True)
        safe_context = html.escape(context_sentence, quote=True)
        safe_link = html.escape(link, quote=True)
        html_body = (
            '<div style="font-family: Arial, Helvetica, sans-serif; max-width: 600px; margin: 0 auto;">'
            f"<p>Hello {safe_name},</p>"
            f"<p>{safe_context}.</p>"
            f'<p><a href="{safe_link}" style="display: inline-block; padding: 10px 24px;'
            ' background-color: #1a73e8; color: #ffffff; text-decoration: none;'
            ' border-radius: 4px;">Open the form</a></p>'
            f'<p style="font-size: 12px; color: #5f6368;">Or copy this link: {safe_link}</p>'
            f'<p style="font-size: 12px; color: #5f6368;">{expiry_sentence}'
            "This link is unique to you — please don&#39;t forward it.</p>"
            "</div>"
        )
        return subject, text_body, html_body

    @staticmethod
    def _effective_tenant_id(tenant_id: str | None = None) -> str | None:
        """The tenant a secret lookup should scope to, or None when there is none.

        An explicit `tenant_id` wins -- the admin endpoints inspect a tenant they are
        not "in", and a super-admin request carries no single ambient tenant. Otherwise
        the active tenant context, resolved through `get_tenant_id()` rather than `g`
        alone: the notification worker sets the tenant in the ContextVar with no request
        context, where a `g`-only read finds nothing and every send looks like
        `smtp_unconfigured`."""
        if tenant_id is not None:
            return tenant_id
        from m8flow_backend.auth.tenant_context import get_tenant_id

        try:
            return get_tenant_id(warn_on_default=False)
        except RuntimeError:
            # No active tenant at all -- treat as "not configured" so a misconfigured
            # caller leaves the request retryable rather than crashing the worker.
            return None

    @classmethod
    def _smtp_values(cls, tenant_id: str | None = None) -> tuple[set[str], dict[str, str | None]]:
        """Which NATS_SMTP_* keys the tenant has stored, and each one's usable value (None
        when blank or unreadable). Every stored key is read exactly once.

        A key stored as a configuration variable is read only from that variable (a sensitive
        one from the secret provider, Vault when enabled). A plain tenant secret of the same
        name counts only when no such variable exists, for tenants set up before configuration
        variables; so an unreadable variable is reported as unreadable instead of being
        silently replaced by an old secret."""
        from m8flow_backend.errors import ApiError
        from m8flow_backend import secrets as SecretService
        from m8flow_backend.db import current_session
        from m8flow_backend.secrets import named_values

        effective_tenant_id = cls._effective_tenant_id(tenant_id)
        if effective_tenant_id is None:
            # `list_secret_keys(tenant_id=None)` spans every tenant; reporting another
            # tenant's keys as this one's is worse than reporting none.
            return set(), {}
        session = current_session()
        wanted = tuple(SMTP_SECRET_KEYS.values())
        variables = named_values.names_present(session, tenant_id=effective_tenant_id, names=wanted)
        legacy = (set(SecretService.list_secret_keys(session, tenant_id=effective_tenant_id)) & set(wanted)) - variables
        values: dict[str, str | None] = {}
        for key in variables | legacy:
            try:
                if key in variables:
                    raw = named_values.value_by_name(session, tenant_id=effective_tenant_id, name=key)
                else:
                    raw = SecretService.get_secret_value(session, tenant_id=effective_tenant_id, key=key)
            except ApiError:
                raw = None
            values[key] = (raw or "").strip() or None
        return variables | legacy, values

    @classmethod
    def resolve_smtp_settings(cls, tenant_id: str | None = None) -> dict[str, Any] | None:
        """Per-tenant SMTP config from the recipient tenant's NATS_SMTP_* settings.

        Uses the active tenant context unless `tenant_id` names one. Returns None when
        the tenant has not configured SMTP (host and from_email are the minimum needed
        to send) -- REQUIRED_SMTP_SECRET_KEYS must stay exactly that pair."""
        _present, values = cls._smtp_values(tenant_id)
        host = values.get(SMTP_SECRET_KEYS["host"])
        from_email = values.get(SMTP_SECRET_KEYS["from_email"])
        if not host or not from_email:
            return None

        port_raw = values.get(SMTP_SECRET_KEYS["port"])
        try:
            port = int(port_raw) if port_raw else 587
        except ValueError:
            port = 587

        return {
            "host": host,
            "port": port,
            "username": values.get(SMTP_SECRET_KEYS["username"]),
            "password": values.get(SMTP_SECRET_KEYS["password"]),
            "from_email": from_email,
            "starttls": _is_truthy(values.get(SMTP_SECRET_KEYS["starttls"])),
            "ssl": _is_truthy(values.get(SMTP_SECRET_KEYS["ssl"])),
        }

    @classmethod
    def smtp_readiness(
        cls,
        tenant_id: str | None = None,
        snapshot: tuple[set[str], dict[str, str | None]] | None = None,
    ) -> dict[str, Any]:
        """Whether the tenant can send, and why not when it cannot.

        Separates a key that was never set from one that is stored but does not resolve
        to a usable value (blank, or undecryptable because the backend encryption key
        changed). Both block sending but need completely different fixes, so the reason an
        admin reads must not collapse them into "missing". `snapshot` reuses an earlier
        `_smtp_values` read."""
        present, values = snapshot if snapshot is not None else cls._smtp_values(tenant_id)
        missing: list[str] = []
        unreadable: list[str] = []
        for key in REQUIRED_SMTP_SECRET_KEYS:
            if values.get(key):
                continue
            (unreadable if key in present else missing).append(key)

        if unreadable:
            reason = (
                "SMTP settings exist but could not be read (blank value, or the backend"
                " encryption key changed): " + ", ".join(unreadable)
            )
        elif missing:
            reason = "SMTP is not configured for this tenant. Missing required settings: " + ", ".join(missing)
        else:
            reason = None
        return {
            "missing": missing,
            "unreadable": unreadable,
            "unusable": missing + unreadable,
            "reason": reason,
            "ok": reason is None,
        }

    @classmethod
    def smtp_configuration_status(cls, tenant_id: str | None = None) -> dict[str, Any]:
        """Whether the tenant can send external-form emails, and which NATS_SMTP_* keys it
        still needs. Returns key *names* only -- never a value.

        ``configured_keys`` lists keys that resolve to a usable (decryptable, non-blank)
        value, including optional ones. Being stored alone is not enough."""
        snapshot = cls._smtp_values(tenant_id)
        readiness = cls.smtp_readiness(tenant_id, snapshot=snapshot)
        configured_keys = sorted(key for key, value in snapshot[1].items() if value)
        return {
            "configured": readiness["ok"],
            "required_keys": list(REQUIRED_SMTP_SECRET_KEYS),
            "optional_keys": list(OPTIONAL_SMTP_SECRET_KEYS),
            "missing_required_keys": readiness["unusable"],
            "unreadable_keys": readiness["unreadable"],
            "reason": readiness["reason"],
            "configured_keys": configured_keys,
        }

    @classmethod
    def mark_smtp_unconfigured(cls, request_ids: list[int], reason: str) -> list[int]:
        """Park requests that cannot be emailed because the tenant has no usable SMTP config,
        returning the ids actually parked.

        'smtp_unconfigured' is outside CLAIMABLE_STATUSES, so the sweep stops considering
        these rows entirely -- this is what ends the indefinite retry loop. The status
        guard mirrors release_failed(): a row the recipient just submitted, or one another
        worker already claimed, is left alone."""
        if not request_ids:
            return []
        now = int(time.time())
        # Lock the eligible rows, then update exactly those: portable where UPDATE ...
        # RETURNING is not (MySQL), and the lock keeps a concurrent claim from slipping in
        # between the two statements on databases that support it.
        parked = list(
            db.session.scalars(
                select(ExternalFormRequestModel.id)
                .where(ExternalFormRequestModel.id.in_(request_ids), _claimable(now))
                .with_for_update()
            )
        )
        if not parked:
            db.session.commit()
            return []
        db.session.execute(
            sa_update(ExternalFormRequestModel)
            .where(ExternalFormRequestModel.id.in_(parked))
            .values(
                status=ExternalFormRequestStatus.smtp_unconfigured.value,
                notified_at_in_seconds=None,
                updated_at=datetime.fromtimestamp(now, timezone.utc),
                last_error=truncate_last_error(reason),
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        return parked

    @classmethod
    def revive_smtp_unconfigured(cls, tenant_id: str) -> int:
        """Return every parked request of one tenant to the retry queue.

        Called by the worker's sweep once the tenant's SMTP secrets appear. attempts is
        reset because the parked attempts were never real delivery attempts -- they
        burned no SMTP connection. `tenant_id` is mandatory: unscoped, this statement
        would revive parked rows across every tenant. Re-issuing one specific row is
        `ExternalFormService.reissue`."""
        now = int(time.time())
        result = db.session.execute(
            sa_update(ExternalFormRequestModel)
            .where(
                ExternalFormRequestModel.status == ExternalFormRequestStatus.smtp_unconfigured.value,
                ExternalFormRequestModel.m8f_tenant_id == tenant_id,
            )
            .values(
                status=ExternalFormRequestStatus.pending.value,
                notified_at_in_seconds=None,
                attempts=0,
                updated_at=datetime.fromtimestamp(now, timezone.utc),
                last_error=None,
            )
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        return result.rowcount

    @classmethod
    def tenants_with_parked_requests(cls) -> list[str]:
        """Tenant ids holding requests parked as smtp_unconfigured. Runs cross-tenant --
        call without tenant context, like sweep_candidates()."""
        rows = (
            db.session.query(ExternalFormRequestModel.m8f_tenant_id)
            .filter(ExternalFormRequestModel.status == ExternalFormRequestStatus.smtp_unconfigured.value)
            .distinct()
            .all()
        )
        return [row.m8f_tenant_id for row in rows]

    @staticmethod
    def send_email(settings: dict[str, Any], to_email: str, subject: str, text_body: str, html_body: str) -> None:
        # Surfaces the negotiated transport so a "Connection unexpectedly closed" (plaintext
        # hitting an implicit-TLS port) vs auth issue is obvious from the logs. Every value here
        # comes from the tenant's secret store, so only comparison results are logged -- never
        # host/port/credentials (CodeQL py/clear-text-logging-sensitive-data).
        LOGGER.info(
            "external-form-notify: connecting ssl=%s starttls=%s auth=%s",
            settings["ssl"] is True,
            settings["starttls"] is True,
            settings["username"] not in (None, "") and settings["password"] not in (None, ""),
        )
        send_smtp_message(
            host=settings["host"],
            port=settings["port"],
            from_address=settings["from_email"],
            to_address=to_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            use_ssl=settings["ssl"],
            use_tls=settings["starttls"],
            username=settings["username"],
            password=settings["password"],
        )

    @classmethod
    def notify(cls, request_id: int) -> str:
        """Claim and email one request; returns a status string for logging.
        Safe to call repeatedly and concurrently — the claim makes it idempotent."""
        row = db.session.query(ExternalFormRequestModel).filter_by(id=request_id).first()
        if row is None:
            LOGGER.warning("external-form-notify: unknown request id=%s", request_id)
            return "skipped:unknown_request"

        # Local import kept from the old cycle-avoidance layout; the cycle is gone (SEND_LEASE_SECONDS
        # moved to external_form_service), see test_external_form_import_cycle.py.
        from m8flow_backend.services.external_form_service import ExternalFormService

        human_task = None
        try:
            human_task = ExternalFormService.human_task_for(row)
        except Exception:
            LOGGER.warning(
                "external-form-notify: could not read the task for instance=%s", row.process_instance_id, exc_info=True
            )
        # Never email a link that can no longer complete its task.
        if ExternalFormService.cancel_if_task_closed(row, human_task):
            return "skipped:task_closed"

        smtp_settings = cls.resolve_smtp_settings(row.m8f_tenant_id)
        if smtp_settings is None:
            # Retrying cannot help until an admin fixes the configuration, so park the row
            # in a terminal status rather than leaving it pending for the sweep to re-pick
            # forever. revive_smtp_unconfigured() brings it back once SMTP is usable.
            readiness = cls.smtp_readiness(row.m8f_tenant_id)
            reason = readiness["reason"] or "SMTP configuration could not be resolved for this tenant."
            cls.mark_smtp_unconfigured([row.id], reason)
            LOGGER.error(
                "external-form-notify: cannot send for tenant=%s; parking request id=%s"
                " instance=%s task=%s recipient_user_id=%s as smtp_unconfigured. %s",
                row.m8f_tenant_id,
                row.id,
                row.process_instance_id,
                row.task_guid,
                row.recipient_user_id,
                reason,
            )
            return "skipped:smtp_unconfigured"
        # The externalFormUrl extension is modeler-controlled; refuse to email anything
        # but a web link (blocks javascript:/data: schemes in the href).
        link_scheme = urlsplit(cls.build_secure_link(row)).scheme.lower()
        if link_scheme not in ("http", "https"):
            LOGGER.error(
                "external-form-notify: refusing to email link with scheme '%s' for task=%s instance=%s",
                link_scheme or "(none)",
                row.task_guid,
                row.process_instance_id,
            )
            if cls.claim(row.id):
                cls.release_failed(row.id, f"external form link scheme '{link_scheme}' is not http/https")
            return "skipped:unsafe_url"
        if not cls.claim(row.id):
            return "skipped:not_claimable"
        # Reload after the claim: an admin re-issue between the lookup above and the claim
        # rotates reference_id, and the email must carry the link that is valid now.
        db.session.refresh(row)

        work_item = None
        try:
            work_item = db.session.query(WorkItemModel).filter_by(
                process_instance_id=row.process_instance_id, task_guid=row.task_guid
            ).first()
        except Exception:
            LOGGER.warning(
                "external-form-notify: could not enrich email for instance=%s", row.process_instance_id, exc_info=True
            )

        subject, text_body, html_body = cls.render_email(row, work_item)
        try:
            cls.send_email(smtp_settings, row.email, subject, text_body, html_body)
        except Exception as exception:
            db.session.rollback()
            cls.release_failed(row.id, str(exception))
            LOGGER.error(
                "external-form-notify: send failed for task=%s instance=%s attempt=%s: %s",
                row.task_guid,
                row.process_instance_id,
                row.attempts,
                exception,
            )
            return f"failed:{exception}"

        if not cls._record_sent(row.id):
            return "sent:unrecorded"
        LOGGER.info(
            "external-form-notify: sent task=%s instance=%s recipient=%s",
            row.task_guid,
            row.process_instance_id,
            row.recipient_user_id,
        )
        return "sent"

    @classmethod
    def sweep_candidates(cls, now: int | None = None) -> list[tuple[int, str]]:
        """(id, m8f_tenant_id) of requests still owed an email: never claimed, released
        after a failed send, or stuck mid-send past the lease; not exhausted, and old
        enough that the event fast-path had its chance. Expiry is not checked: claim()
        starts a link's lifetime when it is sent, and notify() retires rows whose task has
        closed. Runs cross-tenant — call without tenant context."""
        if now is None:
            now = int(time.time())
        cutoff = now - notification_sweep_grace_seconds()
        rows = (
            db.session.query(
                ExternalFormRequestModel.id,
                ExternalFormRequestModel.m8f_tenant_id,
            )
            .filter(
                _claimable(now),
                ExternalFormRequestModel.attempts < notification_max_attempts(),
                ExternalFormRequestModel.created_at < datetime.fromtimestamp(cutoff, timezone.utc),
            )
            .order_by(ExternalFormRequestModel.created_at)
            .all()
        )
        return [(row.id, row.m8f_tenant_id) for row in rows]
