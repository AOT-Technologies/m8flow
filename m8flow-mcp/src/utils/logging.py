# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Logging utilities for m8flow MCP server."""

from __future__ import annotations

import logging
import sys
from typing import Any

from src.config import settings

try:
    from m8flow_telemetry.bootstrap import is_telemetry_enabled, setup

    from src.utils.context import get_tenant_id
except ImportError:  # pragma: no cover
    setup = None
    is_telemetry_enabled = None

    def get_tenant_id() -> str | None:
        return None


def setup_logging() -> None:
    """Configure logging for the application."""
    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(SafeFormatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    logging.basicConfig(level=log_level, handlers=[handler], force=True)

    logging.getLogger().setLevel(log_level)
    for logger_name in list(logging.Logger.manager.loggerDict.keys()):
        existing_logger = logging.getLogger(logger_name)
        existing_logger.setLevel(log_level)

    if setup is not None:
        setup("m8flow-mcp", tenant_resolver=get_tenant_id)

        # m8flow-mcp always calls out to m8flow-backend over the shared httpx
        # client (both stdio and remote transports) — without this, the trace
        # started per tool call in ObservabilityMiddleware never propagates
        # onward via traceparent, breaking cross-service correlation entirely.
        if is_telemetry_enabled is not None and is_telemetry_enabled():
            try:
                from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

                HTTPXClientInstrumentor().instrument()
            except ImportError:
                # httpx instrumentation is an optional extra; run uninstrumented without it.
                pass


# Line breaks other than CR/LF (the boundaries str.splitlines() uses) plus ESC, which starts ANSI sequences.
_BREAKS = {
    c: (f"\\x{c:02x}" if c < 0x100 else f"\\u{c:04x}")
    for c in (0x0B, 0x0C, 0x1B, 0x1C, 0x1D, 0x1E, 0x85, 0x2028, 0x2029)
}


def _escape_breaks(text: str) -> str:
    # The final replace("\n", ...) is the shape CodeQL's log-injection check recognises as a sanitizer.
    return text.translate(_BREAKS).replace("\r", "\\r").replace("\n", "\\n")


def log_safe(value: object) -> str:
    """Escape backslashes, line breaks and ESC so a caller-supplied value stays on one unambiguous log line."""
    return _escape_breaks(str(value).replace("\\", "\\\\"))


class SafeFormatter(logging.Formatter):
    """Keep every record on its own line: escape breaks in the message, indent traceback lines.

    Covers log calls that do not use log_safe(), and exception text inside tracebacks.
    """

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802 - logging.Formatter API
        record.message = _escape_breaks(record.message)
        return super().formatMessage(record)

    def format(self, record: logging.LogRecord) -> str:
        # The message is already one line, so any further lines are traceback or stack text:
        # indent them so nothing inside an exception message can pass for a new record.
        return "\n    ".join(line.translate({0x1B: "\\x1b"}) for line in super().format(record).splitlines())


def get_logger(name: str | None = None) -> logging.Logger:
    """Get a logger instance."""
    if name is None:
        name = "m8flow-mcp"
    return logging.getLogger(name)


def with_params(params: dict[str, Any]) -> dict[str, Any]:
    """Format parameters for structured logging."""
    return {"extra": params} if params else {}


logger = get_logger("m8flow-mcp")
