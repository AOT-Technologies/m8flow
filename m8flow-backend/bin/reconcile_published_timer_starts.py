# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Backfill timer-start schedules for published models after a core upgrade.

The backend launcher runs this across active tenants after database migrations.
Manual tenant-scoped dry-run/apply modes remain available for operations. The
command is safe to rerun: unchanged active timer jobs retain their IDs and
next-fire times.
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--tenant-id", help="M8Flow tenant ID to reconcile")
    scope.add_argument(
        "--all-tenants",
        action="store_true",
        help="Reconcile all active tenants (used by backend startup)",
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
    parser.add_argument(
        "--system-backfill",
        action="store_true",
        help="Use the narrowly scoped startup backfill policy; requires --all-tenants --apply",
    )
    args = parser.parse_args(argv)
    if args.apply and args.user_id is None:
        if not args.system_backfill:
            parser.error(
                "--user-id is required with --apply unless --system-backfill is used"
            )
    if args.system_backfill and not (args.all_tenants and args.apply):
        parser.error("--system-backfill requires --all-tenants and --apply")
    if args.all_tenants and not args.system_backfill:
        parser.error(
            "--all-tenants is reserved for the automatic --system-backfill mode"
        )

    from flask import g

    from m8flow_backend.app import app as connexion_app
    from m8flow_backend.db import get_session_factory
    from m8flow_backend.services.timer_start_reconciliation import (
        backfill_active_tenants_timer_start_models,
        reconcile_published_timer_start_models,
    )

    # Connexion's FlaskApp is the ASGI wrapper; Flask application context APIs
    # belong to the wrapped Flask instance.
    with connexion_app.app.app_context():
        session = get_session_factory()()
        g.db_session = session
        g.m8flow_owns_db_session = False
        try:
            if args.system_backfill:
                result = backfill_active_tenants_timer_start_models(session)
            else:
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
    scope_label = "active tenants" if args.all_tenants else f"tenant {args.tenant_id}"
    print(
        f"{mode}: {len(result.candidates)} published timer-start model(s) found for {scope_label}."
    )
    for model_id in result.candidates:
        state = "reconciled" if model_id in result.reconciled else "would reconcile"
        print(f"- {model_id}: {state}")
    for model_id, message in result.failures.items():
        print(f"- {model_id}: failed: {message}", file=sys.stderr)
    # Startup mode logs per-model failures and retries them on the next restart;
    # they must not prevent the HTTP service from becoming available.
    return 1 if result.failures and not args.system_backfill else 0


if __name__ == "__main__":
    raise SystemExit(main())
