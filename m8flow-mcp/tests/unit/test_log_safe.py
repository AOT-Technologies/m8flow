# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from src.utils.logging import log_safe


def test_log_safe_escapes_line_breaks() -> None:
    assert log_safe("a\r\nFAKE ERROR\nb") == "a\\r\\nFAKE ERROR\\nb"
    assert log_safe(42) == "42"
