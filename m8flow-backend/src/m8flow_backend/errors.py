# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from typing import Any

from m8flow_core import api
from m8flow_core.errors import (
    AuthorizationError,
    BpmnCoreError,
    InvalidStateError,
    NotFoundError,
    ServiceTaskExecutionError,
    StartConditionNotMetError,
    ValidationError,
)


class ApiError(Exception):
    def __init__(
        self,
        error_code: str,
        message: str,
        status_code: int = 400,
        errors: dict[str, str] | None = None,
        *,
        task_submitted: bool | None = None,
        automatic_step_error_message: str | None = None,
        process_instance_id: int | None = None,
    ) -> None:
        super().__init__(message)
        # Versioned ErrorData schemas define `additionalProperties: string`; checked here
        # so no endpoint can return a shape the contract doesn't allow.
        if errors is not None and not (
            isinstance(errors, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in errors.items())
        ):
            raise TypeError("ApiError.errors must map field names to message strings.")
        self.error_code = error_code
        self.message = message
        self.status_code = status_code
        # Optional per-field messages, keyed by request body field name.
        self.errors = dict(errors) if errors else None
        self.task_submitted = task_submitted
        self.automatic_step_error_message = automatic_step_error_message
        self.process_instance_id = process_instance_id

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {"error_code": self.error_code, "message": self.message}
        if self.errors:
            body["errors"] = self.errors
        if self.task_submitted is not None:
            body["task_submitted"] = self.task_submitted
        if self.automatic_step_error_message is not None:
            body["automatic_step_error_message"] = self.automatic_step_error_message
        if self.process_instance_id is not None:
            body["process_instance_id"] = self.process_instance_id
        return body


def organization_not_found_error(tenant: Any) -> ApiError:
    """The tenant is registered, but the directory has no organization for it."""
    return ApiError(
        "organization_not_found",
        f"Tenant '{tenant.name}' is not set up in Keycloak: its organization could not be found.",
        404,
    )


def map_bpmn_error(exc: BpmnCoreError) -> ApiError:
    if isinstance(exc, api.DataStoreConflictError):
        return ApiError("data_store_conflict", str(exc), 409)
    if isinstance(exc, api.DataStoreExecutionError):
        return ApiError("data_store_error", str(exc), 500)
    if isinstance(exc, AuthorizationError):
        return ApiError("permission_denied", str(exc), 403)
    if isinstance(exc, NotFoundError):
        return ApiError("not_found", str(exc), 404)
    if isinstance(exc, InvalidStateError):
        return ApiError("invalid_state", str(exc), 409)
    if isinstance(exc, StartConditionNotMetError):
        return ApiError("start_condition_not_met", str(exc), 422)
    if isinstance(exc, ValidationError):
        return ApiError("validation_error", str(exc), 400)
    if isinstance(exc, ServiceTaskExecutionError):
        return ApiError("service_task_error", str(exc), 500)
    if getattr(exc, "compensation_recovery_flushed", False):
        return ApiError("compensation_failed", "A compensation handler failed. Resolve the cause before retrying.", 500)
    return ApiError("bpmn_core_error", str(exc), 500)
