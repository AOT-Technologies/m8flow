# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""HTTP connector family template — basic-auth on the profile, URL/payload on the task."""

from __future__ import annotations

from typing import Any

_DOCS_BASE = (
    "https://github.com/AOT-Technologies/m8flow/blob/main/docs/how-to/call-external-services.md"
)

CONNECTOR_TYPE = "http"
SECRET_FIELD_NAMES = ("basic_auth_username", "basic_auth_password")
TASK_FIELD_NAMES = ("url", "headers", "params", "data")


def http_descriptor() -> dict[str, Any]:
    return {
        "id": CONNECTOR_TYPE,
        "definitionId": "m8flow.http.v1",
        "name": "HTTP",
        "description": "Make REST API calls from workflows",
        "category": "integration",
        "icon": "globe",
        "docsUrl": _DOCS_BASE,
        "supportsProfiles": True,
        "groups": [{"id": "authentication", "label": "Authentication"}],
        "profileFields": [
            {
                "id": "basic_auth_username",
                "label": "Basic auth username",
                "type": "text",
                "required": False,
                "group": "authentication",
                # This remains a secret_param for the HTTP connector runtime,
                # but the username is an ordinary, prefillable setting. Only
                # highly sensitive fields are stored in the secret provider.
                "binding": "secret_param",
                "secret": False,
                "isHighlySensitive": False,
                "isPrefillSafe": True,
                "helpText": "Leave both blank for endpoints that do not use HTTP basic auth.",
            },
            {
                "id": "basic_auth_password",
                "label": "Basic auth password",
                "type": "password",
                "required": False,
                "group": "authentication",
                "binding": "secret_param",
                "secret": True,
                "isHighlySensitive": True,
                "isPrefillSafe": False,
            },
        ],
        "taskFields": [
            {
                "id": "url",
                "label": "URL",
                "type": "text",
                "required": True,
                "binding": "task_param",
                "secret": False,
                "example": "https://api.example.com/v1/items",
                "pythonExpression": True,
            },
            {
                "id": "headers",
                "label": "Headers (JSON)",
                "type": "textarea",
                "required": False,
                "binding": "task_param",
                "secret": False,
                "pythonExpression": True,
            },
            {
                "id": "params",
                "label": "Query Params (JSON)",
                "type": "textarea",
                "required": False,
                "binding": "task_param",
                "secret": False,
                "pythonExpression": True,
            },
            {
                "id": "data",
                "label": "Body (JSON)",
                "type": "textarea",
                "required": False,
                "binding": "task_param",
                "secret": False,
                "pythonExpression": True,
            },
        ],
    }
