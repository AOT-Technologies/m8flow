# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Configure and rebuild a tenant's task search projection in bounded transactions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlalchemy import func, select, text

from m8flow_backend.db import get_session_factory
from m8flow_core import api
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.tenant import M8flowTenantModel


def _bind_tenant(session, tenant_id: str) -> None:
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT set_config('app.current_tenant', :tenant, true)"),
            {"tenant": tenant_id},
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--process-model")
    parser.add_argument(
        "--declarations",
        type=Path,
        help="BPMN XML containing the model's complete allowlist",
    )
    parser.add_argument("--after-id", type=int, default=0)
    parser.add_argument(
        "--through-id",
        type=int,
        help="Reuse the upper bound printed by an interrupted run",
    )
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args(argv)
    if args.declarations and (not args.process_model or args.after_id):
        parser.error(
            "--declarations requires --process-model and starts a new backfill"
        )
    if args.after_id < 0 or not 1 <= args.batch_size <= 500:
        parser.error(
            "--after-id must be nonnegative and --batch-size must be between 1 and 500"
        )
    if args.through_id is not None and args.through_id < args.after_id:
        parser.error("--through-id must be at least --after-id")

    index = getattr(api, "task_variable_search", None)
    if index is None:
        parser.error("Install an m8flow-core release with task variable search support")
    factory = get_session_factory()
    cursor = args.after_id
    batches = 0
    try:
        with factory.begin() as session:
            _bind_tenant(session, args.tenant_id)
            if session.get(M8flowTenantModel, args.tenant_id) is None:
                parser.error("Tenant ID was not found")
            if args.declarations:
                index.configure_model(
                    session,
                    tenant_id=args.tenant_id,
                    process_model_identifier=args.process_model,
                    declarations_xml=args.declarations.read_text(encoding="utf-8"),
                )
            through_id = args.through_id
            if through_id is None:
                through_id = (
                    session.scalar(
                        select(func.max(ProcessInstanceModel.id)).where(
                            ProcessInstanceModel.m8f_tenant_id == args.tenant_id,
                        )
                    )
                    or 0
                )
        print(f"Backfill range: after {cursor}, through {through_id}", flush=True)
        while cursor < through_id:
            with factory.begin() as session:
                _bind_tenant(session, args.tenant_id)
                next_cursor = index.backfill_page(
                    session,
                    tenant_id=args.tenant_id,
                    process_model_identifier=args.process_model,
                    after_id=cursor,
                    through_id=through_id,
                    limit=args.batch_size,
                )
            if next_cursor is None:
                break
            cursor = next_cursor
            batches += 1
            print(
                f"Committed batch {batches}; resume with --after-id {cursor} --through-id {through_id}",
                flush=True,
            )
    except Exception as error:
        print(
            f"{type(error).__name__} after {batches} committed batches at cursor {cursor}",
            file=sys.stderr,
        )
        return 1
    print(f"Backfill complete after {batches} committed batches.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
