# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

import logging
import threading

from m8flow_telemetry import bootstrap
from m8flow_telemetry.logging_bridge import M8FLOW_TENANT_ID_ATTR
from opentelemetry import _logs
from opentelemetry.sdk._logs import LogRecordProcessor


def test_setup_bridges_stdlib_logs_with_tenant_attributes(monkeypatch):
    records = []
    providers = []

    class CaptureProcessor(LogRecordProcessor):
        def on_emit(self, record):
            records.append(record.log_record)

        def shutdown(self, timeout_millis=30000):
            pass

        def force_flush(self, timeout_millis=30000):
            return True

    monkeypatch.setattr(bootstrap, "_CONFIGURED", threading.Event())
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://unused:4317")
    monkeypatch.setattr(bootstrap, "OTLPLogExporter", lambda **kwargs: object())
    monkeypatch.setattr(bootstrap, "BatchLogRecordProcessor", lambda exporter: CaptureProcessor())
    monkeypatch.setattr(_logs, "set_logger_provider", providers.append)
    root = logging.getLogger()
    original_handlers = list(root.handlers)

    try:
        assert bootstrap.setup(
            "test-service", tenant_resolver=lambda: "tenant-123", enable_traces=False, enable_metrics=False
        )
        handlers = [handler for handler in root.handlers if handler not in original_handlers]
        assert len(handlers) == 1
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "message %s", ("body",), None)
        handlers[0].handle(record)

        assert len(records) == 1
        assert records[0].body == "message body"
        assert records[0].attributes[M8FLOW_TENANT_ID_ATTR] == "tenant-123"
        assert record.m8flow_tenant_id == "tenant-123"
        assert bootstrap.setup("test-service", enable_traces=False, enable_metrics=False)
        assert root.handlers == [*original_handlers, *handlers]
    finally:
        for handler in list(root.handlers):
            if handler not in original_handlers:
                root.removeHandler(handler)
                handler.close()
        for provider in providers:
            provider.shutdown()


def test_setup_without_endpoint_leaves_logging_unchanged(monkeypatch):
    monkeypatch.setattr(bootstrap, "_CONFIGURED", threading.Event())
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    handlers = list(logging.getLogger().handlers)

    assert bootstrap.setup("test-service") is False
    assert logging.getLogger().handlers == handlers
