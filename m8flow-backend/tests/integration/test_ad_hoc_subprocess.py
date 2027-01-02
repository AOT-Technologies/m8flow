# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""An ad-hoc sub-process offers its tasks together and ends on its condition."""

import pytest
from m8flow_core import api

from .support import FIXTURES, new_tenant_id, provision_member, tenant_session

pytestmark = [
    pytest.mark.usefixtures("host_db"),
    pytest.mark.skipif(
        not hasattr(api, "validate_ad_hoc_bpmn"), reason="The installed core has no ad-hoc sub-processes"
    ),
]
MODEL = "onboarding/checks"
SOURCE = (FIXTURES / "ad_hoc" / "row54-adhoc-subprocess.bpmn").read_text(encoding="utf-8")


def _publish(tenant_id, source=SOURCE):
    from m8flow_backend.catalog import versioned

    with tenant_session(tenant_id) as session:
        admin = provision_member(session, tenant_id=tenant_id, role="tenant-admin")
        model = versioned.create(
            session, tenant_id, MODEL, name="Onboarding", files={"onboarding.bpmn": source.encode()}
        )
        versioned.publish(session, model, user_id=admin.id, username=admin.username)
        assert model.status == "published"
        return admin.id


def test_remaining_task_is_cancelled_once_the_required_ones_are_done():
    from m8flow_backend import workflow

    tenant = new_tenant_id("ad-hoc")
    user_id = _publish(tenant)
    with tenant_session(tenant) as session:
        instance_id = workflow.start(
            session, tenant_id=tenant, user_id=user_id, process_model_identifier=MODEL
        ).id

    def pending():
        with tenant_session(tenant) as session:
            return {
                item.task_name: item.id
                for item in workflow.list_pending_tasks(session, tenant_id=tenant, user_id=user_id)
                if item.process_instance_id == instance_id
            }

    def complete(name, **values):
        ids = {"tenant_id": tenant, "user_id": user_id, "work_item_id": pending()[name]}
        with tenant_session(tenant) as session:
            workflow.claim(session, **ids)
            workflow.complete(session, **ids, task_payload=values)

    assert set(pending()) == {"Adhoc_docs", "Adhoc_bg", "Adhoc_notes"}
    complete("Adhoc_bg", background_checked=True)
    assert set(pending()) == {"Adhoc_docs", "Adhoc_notes"}
    complete("Adhoc_docs", docs_verified=True)
    assert set(pending()) == {"Task_done"}

    with tenant_session(tenant) as session:
        detail = workflow.get_instance_detail_for_designer(
            session, tenant_id=tenant, process_instance_id=instance_id
        )
    states = {task["bpmn_identifier"]: task["state"] for task in detail["tasks"]}
    assert states["Adhoc_docs"] == states["Adhoc_bg"] == states["Adhoc_checks"] == "COMPLETED"
    assert states["Adhoc_notes"] == "CANCELLED"

    complete("Task_done")
    with tenant_session(tenant) as session:
        values = workflow._process_data(session, tenant_id=tenant, process_instance_id=instance_id)
    assert values["docs_verified"] is values["background_checked"] is True


def test_sequential_ordering_is_refused_on_save():
    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError, match="Adhoc_checks.*ordering") as error:
        _publish(new_tenant_id("ad-hoc-sequential"), SOURCE.replace('"Parallel"', '"Sequential"'))
    assert error.value.error_code == "unsupported_bpmn"
