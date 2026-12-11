# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

import logging
import re

from src.utils.logging import SafeFormatter, log_safe

FORGED = "boom\r\nFAKE CRITICAL forged\x0bline two\x1b[31mred"


def test_log_safe_escapes_line_breaks_and_esc() -> None:
    assert log_safe("a\r\nb") == "a\\r\\nb"
    assert log_safe("v\x0bf\x0cn\x85l p e\x1b[") == "v\\x0bf\\x0cn\\x85l\\u2028p\\u2029e\\x1b["
    assert log_safe(42) == "42"


def test_log_safe_is_unambiguous() -> None:
    # A literal backslash-n must not log the same as an escaped newline.
    assert log_safe("a\\nb") != log_safe("a\nb")
    assert log_safe("a\\nb") == "a\\\\nb"


def _format(msg: str, *args: object, exc: BaseException | None = None) -> str:
    exc_info = (type(exc), exc, exc.__traceback__) if exc else None
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, msg, args, exc_info)
    return SafeFormatter("%(levelname)s %(message)s").format(record)


def test_formatter_keeps_unsanitized_message_on_one_line() -> None:
    out = _format("Deleted: %s", FORGED)
    assert len(out.splitlines()) == 1
    assert "\x1b" not in out


def test_formatter_indents_exception_text_in_traceback() -> None:
    try:
        try:
            raise RuntimeError(FORGED)
        except RuntimeError as inner:
            raise ValueError(f"wrapped: {inner}") from inner
    except ValueError as e:
        out = _format("Unexpected error during request to %s", "/v1.0/x", exc=e)

    lines = out.splitlines()
    assert lines[0] == "ERROR Unexpected error during request to /v1.0/x"
    assert lines[1] == "    Traceback (most recent call last):"
    # Every line after the record's first is indented, so nothing in the traceback can pass for a new record.
    assert all(re.match(r"\s", line) for line in lines[1:])
    assert "\x1b" not in out
    assert any("FAKE CRITICAL forged" in line for line in lines)


def test_setup_logging_installs_safe_formatter(monkeypatch, capsys) -> None:
    """The handler setup_logging() configures must apply SafeFormatter to real output."""
    from src.utils.logging import setup_logging

    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    saved_levels = {
        name: lg.level for name, lg in logging.Logger.manager.loggerDict.items() if isinstance(lg, logging.Logger)
    }
    try:
        setup_logging()
        try:
            raise RuntimeError("boom\r\nFAKE - demo - CRITICAL - forged in exception")
        except RuntimeError:
            logging.getLogger("test.setup_logging").exception("Deleted: %s", "x\nFAKE - forged in message")
        for handler in root.handlers:
            handler.flush()
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        for name, level in saved_levels.items():
            logging.getLogger(name).setLevel(level)

    lines = [line for line in capsys.readouterr().err.splitlines() if line]
    first = next(i for i, line in enumerate(lines) if "test.setup_logging" in line)
    record = lines[first:]
    assert record[0].endswith("ERROR - Deleted: x\\nFAKE - forged in message")
    assert record[1] == "    Traceback (most recent call last):"
    # Every line after the first belongs to this record and is indented, including the forged one.
    assert all(re.match(r"\s", line) for line in record[1:])
    assert any("FAKE - demo - CRITICAL - forged in exception" in line for line in record[1:])
