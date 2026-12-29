# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""One business key starts one instance, on real core, Postgres, and RLS."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import sqlalchemy as sa

from .support import new_tenant_id, provision_member, save_model, tenant_session
from .test_service_tasks import connector_proxy  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("host_db")

SAMPLES = Path(__file__).resolve().parents[3] / "docs/examples/business-key"
MODEL = "invoices/approval"
STARTS = 10


def _published_model(tenant_id: str, fixture: str = "invoice_approval_poc.bpmn", xml: str | None = None) -> int:
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture=fixture, xml=xml)
        return editor.id


def _start(tenant_id: str, user_id: int, key: str | None) -> int:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return workflow.start(
            session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=MODEL, business_key=key,
        ).id


def test_starts_at_the_same_moment_create_one_instance(admin_engine):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend.errors import ApiError

    tenant_id = new_tenant_id("business-key")
    user_id = _published_model(tenant_id)
    barrier = Barrier(STARTS)

    def start(_attempt: int) -> int | ApiError:
        barrier.wait(timeout=10)
        try:
            return _start(tenant_id, user_id, "ORD-1001")
        except ApiError as error:
            return error

    with ThreadPoolExecutor(max_workers=STARTS) as pool:
        results = list(pool.map(start, range(STARTS), timeout=60))

    started = [result for result in results if isinstance(result, int)]
    refused = [result.to_dict() for result in results if isinstance(result, ApiError)]
    assert len(started) == 1
    assert [(body["error_code"], body["processInstanceId"]) for body in refused] == [
        ("duplicate_business_key", started[0])
    ] * (STARTS - 1)
    table = ProcessInstanceModel.__table__
    with admin_engine.connect() as connection:
        rows = connection.execute(
            sa.select(table.c.id, table.c.business_key).where(table.c.m8f_tenant_id == tenant_id)
        ).all()
    assert rows == [(started[0], "ORD-1001")]


def test_failed_first_start_is_the_instance_a_repeat_is_pointed_to():
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    tenant_id = new_tenant_id("business-key-error")
    user_id = _published_model(tenant_id, "failing_script_start.bpmn")

    with pytest.raises(ApiError) as failed:
        _start(tenant_id, user_id, "ORD-1001")
    with pytest.raises(ApiError) as repeated:
        _start(tenant_id, user_id, "ORD-1001")

    instance_id = failed.value.process_instance_id
    assert (failed.value.status_code, repeated.value.status_code) == (422, 409)
    assert repeated.value.details == {"processInstanceId": instance_id, "status": "error"}

    with tenant_session(tenant_id) as session:
        workflow.terminate_instance(session, tenant_id=tenant_id, process_instance_id=instance_id, user_id=user_id)
    with pytest.raises(ApiError) as restarted:
        _start(tenant_id, user_id, "ORD-1001")
    assert restarted.value.process_instance_id not in (None, instance_id)


def test_database_refuses_a_changed_key(admin_engine):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    tenant_id = new_tenant_id("business-key-fixed")
    instance_id = _start(tenant_id, _published_model(tenant_id), "ORD-1001")
    table = ProcessInstanceModel.__table__
    with admin_engine.connect() as connection:
        for key in ("ORD-2", None):
            with pytest.raises(sa.exc.IntegrityError, match="cannot be changed"), connection.begin():
                connection.execute(table.update().where(table.c.id == instance_id).values(business_key=key))
        assert connection.scalar(sa.select(table.c.business_key).where(table.c.id == instance_id)) == "ORD-1001"


def test_row_level_security_keeps_tenants_keys_apart():
    first, second = new_tenant_id("business-key-a"), new_tenant_id("business-key-b")
    started = [_start(tenant_id, _published_model(tenant_id), "ORD-1001") for tenant_id in (first, second)]
    assert len(set(started)) == 2


def _run_sample(name: str, key: str | None) -> tuple[str, list[str], dict]:
    """Start a sample of docs/examples/business-key: its status, open tasks, and data once they are done."""
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend import workflow

    tenant_id = new_tenant_id("business-key-sample")
    user_id = _published_model(tenant_id, xml=(SAMPLES / f"{name}.bpmn").read_text(encoding="utf-8"))
    instance_id = _start(tenant_id, user_id, key)
    with tenant_session(tenant_id) as session:
        status = session.get(ProcessInstanceModel, instance_id).status
        items = workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
        names = [item.task_model.task_definition.bpmn_name for item in items]
        for item in items:
            workflow.claim(session, tenant_id=tenant_id, work_item_id=item.id, user_id=user_id)
            workflow.complete(session, tenant_id=tenant_id, work_item_id=item.id, user_id=user_id, task_payload={})
    with tenant_session(tenant_id) as session:
        return status, names, workflow._process_data(session, tenant_id=tenant_id, process_instance_id=instance_id)


@pytest.mark.parametrize(
    "sample, key, status, tasks, variable, value",
    [
        ("order-approval", "ORD-1001", "user_input_required", ["Approve order"], "order_reference", "ORD-1001"),
        ("order-approval", None, "user_input_required", ["Approve order"], "order_reference", None),
        ("order-finishes-at-once", "ORD-1001", "complete", [], "order_reference", "ORD-1001"),
        ("key-is-read-only", "ORD-1001", "user_input_required", ["Check the key"], "key_after_change", "ORD-1001"),
        ("route-by-key", "VIP-7", "user_input_required", ["Handle VIP order"], None, None),
        ("route-by-key", "ORD-7", "user_input_required", ["Handle normal order"], None, None),
        ("route-by-key", None, "user_input_required", ["Handle normal order"], None, None),
    ],
)
def test_sample_does_what_its_readme_says(sample, key, status, tasks, variable, value):
    actual_status, actual_tasks, data = _run_sample(sample, key)
    assert (actual_status, actual_tasks) == (status, tasks)
    if variable:
        assert data[variable] == value


def test_payment_sample_sends_its_idempotency_key(connector_proxy):  # noqa: F811
    status, tasks, _ = _run_sample("order-payment", "ORD-1001")
    assert (status, tasks) == ("user_input_required", ["Check payment"])
    [(_, payload)] = connector_proxy.posts
    assert payload["headers"] == {"Idempotency-Key": "ORD-1001-ChargeCard"}


def test_failing_sample_holds_its_key_until_it_is_terminated():
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    tenant_id = new_tenant_id("business-key-sample")
    user_id = _published_model(tenant_id, xml=(SAMPLES / "order-fails-at-start.bpmn").read_text(encoding="utf-8"))
    with pytest.raises(ApiError) as failed:
        _start(tenant_id, user_id, "ORD-1001")
    with pytest.raises(ApiError) as refused:
        _start(tenant_id, user_id, "ORD-1001")
    assert (failed.value.status_code, refused.value.status_code) == (422, 409)
    with tenant_session(tenant_id) as session:
        workflow.terminate_instance(
            session, tenant_id=tenant_id, process_instance_id=failed.value.process_instance_id, user_id=user_id
        )
    with pytest.raises(ApiError) as restarted:
        _start(tenant_id, user_id, "ORD-1001")
    assert restarted.value.status_code == 422
