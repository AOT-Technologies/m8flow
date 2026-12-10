# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal gateway races on migrated PostgreSQL with row-level security."""

import pytest

from .signal_gateway_support import exercise_gateway, start_gateway

pytestmark = pytest.mark.usefixtures("host_db")


@pytest.mark.parametrize("winner", ["signal", "timer"])
def test_signal_gateway_race_on_postgres(winner):
    exercise_gateway(start_gateway(), winner)
