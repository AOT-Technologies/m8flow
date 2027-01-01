# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flask import request
from m8flow_core import api
from m8flow_core.errors import ValidationError

from m8flow_backend.errors import ApiError, map_bpmn_error

BUSINESS_KEY_HEADER = "X-M8FLOW-Business-Key"


def business_key_from_request(body: Mapping[str, Any]) -> str | None:
    """The trimmed key from the request header or the ``businessKey`` body field."""
    header = request.headers.get(BUSINESS_KEY_HEADER)
    if header is not None and not header.isascii():
        # HTTP servers read header bytes as Latin-1, which would store another key.
        raise ApiError(
            "validation_error",
            f"{BUSINESS_KEY_HEADER} accepts only ASCII characters. Send this key as businessKey in the body.",
            400,
        )
    try:
        header_key = api.normalize_business_key(header)
        body_key = api.normalize_business_key(body.get("businessKey"))
    except ValidationError as exc:
        raise map_bpmn_error(exc) from exc
    if header_key is not None and body_key is not None and header_key != body_key:
        raise ApiError(
            "business_key_conflict",
            f"The {BUSINESS_KEY_HEADER} header and businessKey in the body are different. Send one key.",
            400,
        )
    return body_key if header_key is None else header_key
