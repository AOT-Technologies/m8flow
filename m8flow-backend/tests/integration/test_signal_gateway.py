# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal gateway races on migrated PostgreSQL with row-level security."""

import pytest

from .signal_gateway_support import (
    exercise_gateway,
    exercise_message_gateway,
    exercise_signal_tenant_isolation,
    start_gateway,
    start_message_gateway,
)

pytestmark = pytest.mark.usefixtures("host_db")


@pytest.mark.parametrize("winner", ["signal", "timer"])
def test_signal_gateway_race_on_postgres(winner):
    exercise_gateway(start_gateway(), winner)


@pytest.mark.parametrize("winner", ["signal", "message"])
def test_signal_message_gateway_race_on_postgres(winner):
    exercise_message_gateway(start_message_gateway(), winner)


def test_signal_gateway_delivery_is_tenant_isolated_on_postgres():
    exercise_signal_tenant_isolation()
