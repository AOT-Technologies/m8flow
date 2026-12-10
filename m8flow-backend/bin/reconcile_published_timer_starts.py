# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Backfill timer-start schedules for published models after a core upgrade.

Run a dry run first. Applying is scoped to one tenant and uses a supplied user
so normal tenant-membership and process-definition import authorization remain
in force. The command is safe to rerun: unchanged active timer jobs retain
their job IDs and next-fire times.
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tenant-id", required=True, help="M8Flow tenant ID to reconcile"
    )
    parser.add_argument(
        "--user-id",
        type=int,
        help="Authorized tenant user ID used for any required BPMN re-import",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Create missing schedules. Without this flag, only list eligible models.",
    )
    args = parser.parse_args(argv)
    if args.apply and args.user_id is None:
        parser.error("--user-id is required with --apply")

    from flask import g

    from m8flow_backend.app import app
    from m8flow_backend.db import get_session_factory
    from m8flow_backend.services.timer_start_reconciliation import (
        reconcile_published_timer_start_models,
    )

    with app.app_context():
        session = get_session_factory()()
        g.db_session = session
        g.m8flow_owns_db_session = False
        try:
            result = reconcile_published_timer_start_models(
                session,
                tenant_id=args.tenant_id,
                user_id=args.user_id or 0,
                apply=args.apply,
            )
        finally:
            g.db_session = None
            session.close()

    mode = "Reconciled" if args.apply else "Dry run"
    print(
        f"{mode}: {len(result.candidates)} published timer-start model(s) found for tenant {args.tenant_id}."
    )
    for model_id in result.candidates:
        state = "reconciled" if model_id in result.reconciled else "would reconcile"
        print(f"- {model_id}: {state}")
    for model_id, message in result.failures.items():
        print(f"- {model_id}: failed: {message}", file=sys.stderr)
    return 1 if result.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
