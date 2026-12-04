# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from flask import g
from sqlalchemy import and_, not_, or_
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from m8flow_backend.errors import ApiError
from m8flow_backend.db import db
from m8flow_core.models.user import UserModel
from m8flow_core.models.work_item import WorkItemModel

from m8flow_backend.config import external_form_link_ttl_seconds
from m8flow_backend.models.external_form_request import OPEN_STATUSES
from m8flow_backend.models.external_form_request import ExternalFormRequestModel
from m8flow_backend.models.external_form_request import ExternalFormRequestStatus
from m8flow_backend.models.external_form_request import truncate_last_error
from m8flow_backend.auth.tenant_context import get_context_tenant_id, set_context_tenant_id
from m8flow_backend.workflow import EXTERNAL_FORM_COMPLETION_FLAG
from m8flow_backend.observability.log_sanitize import sanitize_log_value

LOGGER = logging.getLogger("m8flow.external_forms.service")

# A claim this old belongs to a worker that died mid-send: smtp_client allows 30s per SMTP
# operation, so no live send gets near it. The sweep reclaims such rows.
# Lives here (not in external_form_notification_service) so the two modules don't import each other.
# ponytail: fixed lease; a relay slower than this can be emailed twice -- tune if seen.
SEND_LEASE_SECONDS = 120

# Modeler-set extension property that marks a user task as external-form driven.
# Authored under `spiffworkflow:properties`, which lands in the serialized spec at
# json_metadata["task_definition_properties"]["extensions"]["properties"].
EXTERNAL_FORM_URL_PROPERTY = "externalFormUrl"

# Delivered statuses whose link can lapse unopened; admin_view reports them as expired then.
_DELIVERED_STATUSES = (ExternalFormRequestStatus.notified.value, ExternalFormRequestStatus.failed.value)

# last_error of a link retired because its task closed without it.
TASK_CLOSED_REASON = "The task this link was issued for is no longer open."


class ExternalFormService:
    """External-form request lifecycle and submission round-trip."""

    @staticmethod
    def generate_reference_id() -> str:
        return secrets.token_urlsafe(32)

    @staticmethod
    def _set_tenant_context(tenant_id: str) -> None:
        g.m8flow_tenant_id = tenant_id
        if get_context_tenant_id() != tenant_id:
            g._m8flow_ctx_token = set_context_tenant_id(tenant_id)

    @classmethod
    def create_requests_for_task(
        cls,
        *,
        tenant_id: str,
        process_instance_id: int,
        task_guid: str,
        external_form_url: str,
        recipients: list[dict[str, Any]],
        expires_at_in_seconds: int | None = None,
    ) -> list[ExternalFormRequestModel]:
        """Create one PENDING row per recipient ({user_id, email, user_details?}).
        Recipients already holding an actionable link are skipped, so event
        redelivery never issues duplicate links."""
        if expires_at_in_seconds is None:
            expires_at_in_seconds = int(time.time()) + external_form_link_ttl_seconds()

        existing_user_ids = {
            row.recipient_user_id
            for row in db.session.query(ExternalFormRequestModel).filter(
                ExternalFormRequestModel.process_instance_id == process_instance_id,
                ExternalFormRequestModel.task_guid == task_guid,
                # OPEN, not ACTIONABLE: a failed send or a row parked as
                # smtp_unconfigured is not submittable but is still this recipient's
                # live request. Narrowing this to ACTIONABLE would issue a second row
                # (and a second link) every time the producer re-runs for the instance.
                ExternalFormRequestModel.status.in_(OPEN_STATUSES),
            ).all()
        }

        created: list[ExternalFormRequestModel] = []
        for recipient in recipients:
            user_id = recipient["user_id"]
            if user_id in existing_user_ids:
                LOGGER.info(
                    "external-form: skipping duplicate request for user=%s task=%s instance=%s",
                    user_id,
                    task_guid,
                    process_instance_id,
                )
                continue
            row = ExternalFormRequestModel(
                m8f_tenant_id=tenant_id,
                reference_id=cls.generate_reference_id(),
                process_instance_id=process_instance_id,
                task_guid=task_guid,
                recipient_user_id=user_id,
                email=recipient["email"],
                user_details=recipient.get("user_details"),
                external_form_url=external_form_url,
                status=ExternalFormRequestStatus.pending.value,
                expires_at_in_seconds=expires_at_in_seconds,
                attempts=0,
            )
            db.session.add(row)
            created.append(row)

        try:
            db.session.commit()
        except Exception as exception:
            db.session.rollback()
            raise ApiError(
                error_code="database_error",
                message=f"Error saving external form requests: {str(exception)}",
                status_code=500,
            ) from exception
        return created

    @classmethod
    def _find_request_or_raise(cls, reference_id: str, for_update: bool = False) -> ExternalFormRequestModel:
        query = db.session.query(ExternalFormRequestModel).filter_by(reference_id=reference_id)
        if for_update:
            query = query.with_for_update()
        row = query.first()
        if row is None:
            LOGGER.warning("external-form: unknown reference_id presented")
            raise ApiError(
                error_code="invalid_reference_id",
                message="No external form request was found for this link.",
                status_code=404,
            )
        return row

    @classmethod
    def _expire_if_needed(cls, row: ExternalFormRequestModel) -> None:
        if (
            row.status in OPEN_STATUSES
            and row.expires_at_in_seconds is not None
            and row.expires_at_in_seconds < int(time.time())
        ):
            row.status = ExternalFormRequestStatus.expired.value
            db.session.commit()

    @staticmethod
    def human_task_for(row: ExternalFormRequestModel) -> WorkItemModel | None:
        """The normalized work item a link completes, or None when it is missing."""
        return (
            db.session.query(WorkItemModel)
            .filter_by(process_instance_id=row.process_instance_id, task_guid=row.task_guid)
            .first()
        )

    @classmethod
    def cancel_if_task_closed(cls, row: ExternalFormRequestModel, work_item: WorkItemModel | None) -> bool:
        """Retire an open link whose task closed without it (instance terminated, task
        cancelled by a boundary event, ...). True when the row is cancelled.

        Only positive evidence counts: core closes a task with completed=True. A missing
        task row leaves the link alone; submit() already refuses that case with a 404."""
        if row.status in OPEN_STATUSES and work_item is not None and work_item.completed:
            row.status = ExternalFormRequestStatus.cancelled.value
            row.last_error = TASK_CLOSED_REASON
            row.updated_at = datetime.now(timezone.utc)
            db.session.commit()
            # Often reached from a read (the public link lookup), so say where it happened.
            LOGGER.info(
                "external-form: cancelled request id=%s instance=%s task=%s; its task had closed",
                row.id,
                row.process_instance_id,
                row.task_guid,
            )
        return row.status == ExternalFormRequestStatus.cancelled.value

    @classmethod
    def cancel_open_requests(cls, session: Session, *, tenant_id: str, process_instance_id: int) -> int:
        """Retire every open link of one process instance, e.g. when it is terminated.
        Joins the caller's transaction; the caller commits."""
        return session.execute(
            sa_update(ExternalFormRequestModel)
            .where(
                ExternalFormRequestModel.m8f_tenant_id == tenant_id,
                ExternalFormRequestModel.process_instance_id == process_instance_id,
                ExternalFormRequestModel.status.in_(OPEN_STATUSES),
            )
            .values(
                status=ExternalFormRequestStatus.cancelled.value,
                last_error=TASK_CLOSED_REASON,
                updated_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
        ).rowcount

    # Statuses whose link can no longer be re-issued, with the reason an admin reads.
    _NOT_REISSUABLE = {
        ExternalFormRequestStatus.submitted.value: "The recipient already submitted this form.",
        ExternalFormRequestStatus.completed.value: "The recipient already submitted this form.",
        ExternalFormRequestStatus.superseded.value: "Another recipient already completed this task.",
        ExternalFormRequestStatus.cancelled.value: (
            "Its task is no longer open: the process instance was terminated or the task was closed."
        ),
    }

    @staticmethod
    def _send_in_flight(row: ExternalFormRequestModel, now: int) -> bool:
        """A worker claimed the row within the lease and may still be emailing it."""
        return (
            row.status == ExternalFormRequestStatus.sending.value
            and (row.notified_at_in_seconds or 0) >= now - SEND_LEASE_SECONDS
        )

    @classmethod
    def resend_blocked_reason(cls, row: ExternalFormRequestModel, now: int) -> str | None:
        """Why an admin may not re-issue this link right now, or None when they may."""
        reason = cls._NOT_REISSUABLE.get(row.status)
        if reason is None and cls._send_in_flight(row, now):
            # Rotating the link now would let the in-flight email deliver a dead one.
            reason = "An email for this request is being sent right now. Try again in a few minutes."
        return reason

    @classmethod
    def admin_view(
        cls, row: ExternalFormRequestModel, now: int, work_item: WorkItemModel | None = None
    ) -> dict[str, Any]:
        """to_admin_dict() plus what the admin UI derives its status and actions from.

        effective_status reports a delivered link past its expiry as expired, and an open
        link whose task already closed (e.g. by a boundary event) as cancelled: rows only
        change when the recipient or a resend touches them, so the stored status lags.
        Such a closed row is not resendable -- reissue() would refuse it with a 409, and
        still re-checks at execution time to cover races. stuck_sending flags a claim older
        than the send lease (a worker died mid-send)."""
        view = row.to_admin_dict()
        task_closed = row.status in OPEN_STATUSES and work_item is not None and work_item.completed
        expired = (
            row.status in _DELIVERED_STATUSES
            and row.expires_at_in_seconds is not None
            and row.expires_at_in_seconds < now
        )
        if task_closed:
            view["effective_status"] = ExternalFormRequestStatus.cancelled.value
        elif expired:
            view["effective_status"] = ExternalFormRequestStatus.expired.value
        else:
            view["effective_status"] = row.status
        view["stuck_sending"] = (
            row.status == ExternalFormRequestStatus.sending.value and not cls._send_in_flight(row, now)
        )
        view["resendable"] = not task_closed and cls.resend_blocked_reason(row, now) is None
        view["task_name"] = work_item.task_name if work_item is not None else None
        view["task_title"] = work_item.task_title if work_item is not None else None
        return view

    @staticmethod
    def filter_by_effective_status(query: Any, status: str, now: int) -> Any:
        """Filter a request query on the status admin_view reports, so a list filtered by
        "expired" includes delivered links whose expiry passed unopened, and "notified" or
        "failed" leave those out."""
        model = ExternalFormRequestModel
        lapsed = and_(
            model.status.in_(_DELIVERED_STATUSES),
            model.expires_at_in_seconds.is_not(None),
            model.expires_at_in_seconds < now,
        )
        if status == ExternalFormRequestStatus.expired.value:
            return query.filter(or_(model.status == status, lapsed))
        if status in _DELIVERED_STATUSES:
            return query.filter(model.status == status, not_(lapsed))
        return query.filter(model.status == status)

    @staticmethod
    def work_items_for(rows: list[ExternalFormRequestModel]) -> dict[tuple[int, str], WorkItemModel]:
        """Work items for many rows in one query, keyed by (process_instance_id, task_guid)."""
        if not rows:
            return {}
        items = (
            db.session.query(WorkItemModel)
            .filter(
                WorkItemModel.process_instance_id.in_({row.process_instance_id for row in rows}),
                WorkItemModel.task_guid.in_({row.task_guid for row in rows}),
            )
            .all()
        )
        return {(item.process_instance_id, item.task_guid): item for item in items}

    @classmethod
    def reissue(cls, request_id: int, *, tenant_id: str) -> ExternalFormRequestModel:
        """Admin resend: give the recipient a fresh link -- new reference_id, new expiry --
        and queue it for the notification worker's next sweep.

        Works for any request whose task is still open, including expired, parked, failed
        and delivered ones; otherwise a 409 that says why. Rotating reference_id kills every
        earlier link for the request, so a resend never revives a credential that may have
        expired or leaked. ``tenant_id`` pins the lookup: a bare numeric id would otherwise
        reach any tenant's row."""
        row = (
            db.session.query(ExternalFormRequestModel)
            .filter(
                ExternalFormRequestModel.id == request_id,
                ExternalFormRequestModel.m8f_tenant_id == tenant_id,
            )
            .with_for_update()
            .first()
        )
        if row is None:
            raise ApiError(
                "external_form_request_not_found",
                "No external form notification exists with that id for this tenant.",
                404,
            )

        cls.cancel_if_task_closed(row, cls.human_task_for(row))
        now = int(time.time())
        reason = cls.resend_blocked_reason(row, now)
        if reason:
            raise ApiError(
                "external_form_request_not_resendable",
                f"A notification in status '{row.status}' cannot be resent. {reason}",
                409,
            )

        row.reference_id = cls.generate_reference_id()
        row.status = ExternalFormRequestStatus.pending.value
        row.expires_at_in_seconds = now + external_form_link_ttl_seconds()
        row.notified_at_in_seconds = None
        row.attempts = 0
        row.last_error = None
        row.updated_at = datetime.fromtimestamp(now, timezone.utc)
        db.session.commit()
        LOGGER.info(
            "external-form: re-issued request id=%s task=%s instance=%s",
            row.id,
            row.task_guid,
            row.process_instance_id,
        )
        return row

    @classmethod
    def get_form_context(cls, reference_id: str) -> dict[str, Any]:
        """Context for the external mini-app: always 200 for a known link,
        with ``actionable`` telling the app whether to render the form or a message."""
        row = cls._find_request_or_raise(reference_id)
        cls._expire_if_needed(row)
        cls._set_tenant_context(row.m8f_tenant_id)

        work_item = None
        try:
            work_item = cls.human_task_for(row)
        except Exception:
            LOGGER.warning(
                "external-form: could not read the task for instance=%s", row.process_instance_id, exc_info=True
            )
        cls.cancel_if_task_closed(row, work_item)

        context = row.to_public_dict()
        context["actionable"] = row.is_actionable()
        context["expires_at_in_seconds"] = row.expires_at_in_seconds
        if work_item is not None:
            context["task_name"] = work_item.task_name
            context["task_title"] = work_item.task_title
            context["process_model_display_name"] = work_item.process_model_display_name
        return context

    @classmethod
    def _raise_for_unusable_status(cls, row: ExternalFormRequestModel) -> None:
        if row.status in (
            ExternalFormRequestStatus.submitted.value,
            ExternalFormRequestStatus.completed.value,
        ):
            raise ApiError(
                error_code="already_submitted",
                message="This form has already been submitted.",
                status_code=409,
            )
        if row.status == ExternalFormRequestStatus.superseded.value:
            raise ApiError(
                error_code="reference_superseded",
                message="This task was already completed through another recipient's link.",
                status_code=410,
            )
        if row.status == ExternalFormRequestStatus.expired.value:
            raise ApiError(
                error_code="reference_expired",
                message="This link has expired.",
                status_code=410,
            )
        if row.status == ExternalFormRequestStatus.cancelled.value:
            raise ApiError(
                error_code="reference_cancelled",
                message="This form is no longer needed: the workflow task it belonged to was closed.",
                status_code=410,
            )
        if row.status == ExternalFormRequestStatus.smtp_unconfigured.value:
            # This request was never emailed, so no recipient can legitimately hold its
            # link -- presenting one means it was read out of the database. Refuse it
            # rather than let an operator submit the form as the recipient. The message
            # stays generic: this endpoint is unauthenticated and must not disclose the
            # tenant's mail configuration.
            LOGGER.warning(
                "external-form: refused a request parked as smtp_unconfigured"
                " (id=%s instance=%s task=%s); it was never delivered to its recipient.",
                row.id,
                row.process_instance_id,
                row.task_guid,
            )
            raise ApiError(
                error_code="reference_not_active",
                message="This link is not active.",
                status_code=409,
            )

    @classmethod
    def submit(cls, reference_id: str, form_data: dict[str, Any]) -> dict[str, Any]:
        """Validate the link, store the submission, and resume the workflow.
        First valid submission wins; repeats and late submits are rejected.

        Status update and human-task completion share one DB transaction so a
        crash mid-resume cannot leave the link consumed (``submitted``) while
        the workflow task is still open.
        """
        row = cls._find_request_or_raise(reference_id, for_update=True)
        cls._raise_for_unusable_status(row)
        cls._expire_if_needed(row)
        if row.status == ExternalFormRequestStatus.expired.value:
            cls._raise_for_unusable_status(row)

        cls._set_tenant_context(row.m8f_tenant_id)
        work_item = cls.human_task_for(row)
        if cls.cancel_if_task_closed(row, work_item):
            cls._raise_for_unusable_status(row)

        # Hold the row lock through completion; do not commit ``submitted`` alone.
        row.status = ExternalFormRequestStatus.submitted.value
        row.form_submission_data = form_data

        recipient = db.session.query(UserModel).filter_by(id=row.recipient_user_id).first()
        if recipient is None:
            cls._record_failure(row, "Recipient user no longer exists.")
            raise ApiError(
                error_code="recipient_not_found",
                message="The recipient for this link could not be resolved.",
                status_code=410,
            )
        # Completion is attributed via `user_id`; do not put `recipient` on `g.user`, or the
        # Postgres RLS `after_begin` hook lazy-loads its groups mid-connection and fails.
        # Repeat/late submits are rejected by the row lock plus _raise_for_unusable_status().
        setattr(g, EXTERNAL_FORM_COMPLETION_FLAG, True)

        try:
            # Imported at call time so house patches that rebind this name are honored.
            from m8flow_backend.human_task import submit_external_form as _task_submit_shared

            if work_item is None:
                raise ApiError("not_found", "Work item not found for this form", 404)
            _task_submit_shared(
                db.session,
                tenant_id=row.m8f_tenant_id,
                work_item_id=work_item.id,
                user_id=recipient.id,
                task_payload=form_data,
            )
        except ApiError as api_error:
            if api_error.error_code == "invalid_state":
                # The underlying user task was already completed by another route
                # (e.g. the in-app task page). Nothing left to resume — mark the
                # request terminal and tell the recipient cleanly.
                db.session.rollback()
                row.status = ExternalFormRequestStatus.completed.value
                row.form_submission_data = form_data
                db.session.commit()
                LOGGER.info(
                    "external-form: task already completed via another route for task=%s instance=%s",
                    row.task_guid,
                    row.process_instance_id,
                )
                raise ApiError(
                    error_code="already_submitted",
                    message="This task has already been completed.",
                    status_code=409,
                ) from None
            cls._record_failure(row, f"{api_error.error_code}: {api_error.message}")
            raise
        except Exception as exception:
            cls._record_failure(row, str(exception))
            raise ApiError(
                error_code="workflow_resume_failed",
                message=f"The form was received but the workflow could not be resumed: {str(exception)}",
                status_code=500,
            ) from exception

        row.status = ExternalFormRequestStatus.completed.value
        superseded_count = cls._supersede_siblings(row)
        db.session.commit()
        LOGGER.info(
            "external-form: completed task=%s instance=%s recipient=%s superseded=%s",
            row.task_guid,
            row.process_instance_id,
            row.recipient_user_id,
            superseded_count,
        )
        return {
            "reference_id": row.reference_id,
            "status": row.status,
            "process_instance_id": row.process_instance_id,
        }

    @classmethod
    def _supersede_siblings(cls, row: ExternalFormRequestModel) -> int:
        siblings = db.session.query(ExternalFormRequestModel).filter(
            ExternalFormRequestModel.process_instance_id == row.process_instance_id,
            ExternalFormRequestModel.task_guid == row.task_guid,
            ExternalFormRequestModel.id != row.id,
            ExternalFormRequestModel.status.in_(OPEN_STATUSES),
        ).all()
        for sibling in siblings:
            sibling.status = ExternalFormRequestStatus.superseded.value
        return len(siblings)

    @classmethod
    def _record_failure(cls, row: ExternalFormRequestModel, error_message: str) -> None:
        """Mark a failed resume attempt but keep the link actionable for retry."""
        db.session.rollback()
        row.status = ExternalFormRequestStatus.failed.value
        row.attempts = (row.attempts or 0) + 1
        row.last_error = truncate_last_error(error_message)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            LOGGER.exception("external-form: could not record failure for reference row id=%s", row.id)
        LOGGER.error(
            "external-form: submission failed for task=%s instance=%s: %s",
            row.task_guid,
            row.process_instance_id,
            error_message,
        )

    # ------------------------------------------------------------------
    # Producer: ready external-form tasks -> tracking rows + NATS event
    # ------------------------------------------------------------------

    @classmethod
    def emit_requests_for_ready_tasks(
        cls, session: Session, *, tenant_id: str, process_instance_id: int
    ) -> None:
        """Create tracking rows and publish one notification event per ready
        external-form user task of an instance.

        Called right after a workflow write commits (``workflow.start`` /
        ``workflow.complete``). Best-effort by contract: the caller swallows
        exceptions so a notification-path failure can never break workflow
        execution, and ``create_requests_for_task`` is idempotent so the repeat
        calls an instance receives only ever publish when new rows appear.

        The externalFormUrl extension is read off the committed WorkItemModel
        row (``json_metadata["task_definition_properties"]["extensions"]``), so
        this needs no workflow engine access.

        ponytail: covers the start and human-task-completion paths only. A task
        that becomes ready from a timer/message (scheduler ``run_due``) is not
        emitted -- hook it there too if that combination ships.
        """
        from m8flow_core.models.work_item import WorkItemModel

        ready_tasks = (
            session.query(WorkItemModel)
            .filter_by(
                process_instance_id=process_instance_id,
                m8f_tenant_id=tenant_id,
                completed=False,
            )
            .all()
        )
        for human_task in ready_tasks:
            external_form_url = external_form_url_for_task(human_task)
            if not external_form_url:
                continue

            recipients, skipped = _recipients_for_task(human_task)
            if skipped:
                LOGGER.warning(
                    "external-form: task=%s instance=%s: no email for potential owner(s) %s; skipping them",
                    human_task.task_guid,
                    process_instance_id,
                    skipped,
                )
            if not recipients:
                LOGGER.warning(
                    "external-form: task=%s instance=%s has NO recipients with an email address --"
                    " nobody will be emailed. The task stays completable from the in-app task page.",
                    human_task.task_guid,
                    process_instance_id,
                )
                continue

            created = cls.create_requests_for_task(
                tenant_id=tenant_id,
                process_instance_id=process_instance_id,
                task_guid=human_task.task_guid,
                external_form_url=external_form_url,
                recipients=recipients,
            )
            if not created:
                continue

            try:
                _publish_requests_created(
                    session,
                    tenant_id=tenant_id,
                    process_instance_id=process_instance_id,
                    task_guid=human_task.task_guid,
                    created=created,
                )
            except Exception:
                LOGGER.warning(
                    "external-form: event publish failed for task=%s instance=%s;"
                    " the worker sweep will deliver the email(s)",
                    human_task.task_guid,
                    process_instance_id,
                    exc_info=True,
                )


def external_form_url_for_task(work_item: Any) -> str | None:
    """The task's modeler-set ``externalFormUrl`` extension property, if any."""
    task_model = getattr(work_item, "task_model", None)
    definition = getattr(task_model, "task_definition", None)
    properties = getattr(definition, "properties_json", None)
    extensions = properties.get("extensions") if isinstance(properties, dict) else None
    properties = (extensions or {}).get("properties") if isinstance(extensions, dict) else None
    url = (properties or {}).get(EXTERNAL_FORM_URL_PROPERTY) if isinstance(properties, dict) else None
    if isinstance(url, str) and url.strip():
        return url.strip()
    return None


def _recipients_for_task(human_task: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """(recipients, usernames skipped for want of an email) for a task's potential owners."""
    recipients: list[dict[str, Any]] = []
    skipped: list[str] = []
    for owner in human_task.potential_owners:
        email = (getattr(owner, "email", None) or "").strip()
        if not email:
            skipped.append(getattr(owner, "username", "?"))
            continue
        recipients.append(
            {
                "user_id": owner.id,
                "email": email,
                "user_details": {"username": getattr(owner, "username", None)},
            }
        )
    return recipients, skipped


def _publish_requests_created(
    session: Session,
    *,
    tenant_id: str,
    process_instance_id: int,
    task_guid: str,
    created: list[ExternalFormRequestModel],
) -> None:
    """Fast-path event so the worker emails immediately; the worker's periodic
    sweep is what delivers anything this publish misses."""
    from m8flow_backend.config import nats_enabled

    if not nats_enabled():
        LOGGER.info(
            "external-form: NATS disabled; %s request(s) for task=%s await the worker sweep",
            len(created),
            task_guid,
        )
        return

    from m8flow_backend.models.m8flow_tenant import M8flowTenantModel
    from m8flow_backend.services.nats_service import NatsService

    tenant = session.get(M8flowTenantModel, tenant_id)
    if tenant is None or not tenant.slug:
        LOGGER.warning("external-form: no tenant slug for tenant=%s; skipping event publish", sanitize_log_value(tenant_id))
        return

    NatsService.publish_notification(
        tenant.slug,
        {
            "id": str(uuid.uuid4()),
            "event_type": "external_form.requests_created",
            "tenant_id": tenant_id,
            "tenant_slug": tenant.slug,
            "process_instance_id": process_instance_id,
            "task_guid": task_guid,
            # Row ids, never reference_id: that is the bearer credential in the emailed
            # link, and the broker retains this message indefinitely.
            "request_ids": [row.id for row in created],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
