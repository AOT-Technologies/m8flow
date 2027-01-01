# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""A complex gateway continues after two of three parallel reviews."""

import pytest

from .support import FIXTURES, new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")
MODEL = "reviews/two-of-three"
SOURCE = (FIXTURES / "complex_gateway" / "row66-complex-gateway.bpmn").read_text(encoding="utf-8")


def _publish(tenant_id, source=SOURCE):
    from m8flow_backend.catalog import versioned

    with tenant_session(tenant_id) as session:
        admin = provision_member(session, tenant_id=tenant_id, role="tenant-admin")
        model = versioned.create(
            session, tenant_id, MODEL, name="Two of three", files={"reviews.bpmn": source.encode()}
        )
        versioned.publish(session, model, user_id=admin.id, username=admin.username)
        assert model.status == "published"
        return admin.id


def _state(tenant_id, user_id, instance_id):
    from m8flow_core.models import ProcessInstanceModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return (
            session.get(ProcessInstanceModel, instance_id).status,
            session.query(TaskModel)
            .join(TaskDefinitionModel, TaskModel.task_definition_id == TaskDefinitionModel.id)
            .filter(
                TaskModel.process_instance_id == instance_id,
                TaskDefinitionModel.bpmn_identifier == "Task_proceed",
                TaskModel.state == "COMPLETED",
            )
            .count(),
            {
                item.task_name: item.id
                for item in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
                if item.process_instance_id == instance_id
            },
        )


def test_process_continues_after_two_reviews_and_the_third_stays_open():
    from m8flow_backend import workflow

    tenant = new_tenant_id("complex-gateway")
    user_id = _publish(tenant)
    with tenant_session(tenant) as session:
        instance_id = workflow.start(
            session, tenant_id=tenant, user_id=user_id, process_model_identifier=MODEL
        ).id

    def review(name, decision):
        _status, _proceeded, pending = _state(tenant, user_id, instance_id)
        with tenant_session(tenant) as session:
            workflow.claim(session, tenant_id=tenant, user_id=user_id, work_item_id=pending[f"Task_{name}"])
            workflow.complete(
                session, tenant_id=tenant, user_id=user_id, work_item_id=pending[f"Task_{name}"],
                task_payload={f"{name}_decision": decision},
            )
        return _state(tenant, user_id, instance_id)

    _status, proceeded, pending = review("technical", "Approve")
    assert proceeded == 0
    assert set(pending) == {"Task_legal", "Task_finance"}

    status, proceeded, pending = review("legal", "Reject")
    assert proceeded == 1
    assert set(pending) == {"Task_finance"}
    assert status != "complete"

    assert review("finance", "Late") == ("complete", 1, {})
    with tenant_session(tenant) as session:
        values = workflow._process_data(session, tenant_id=tenant, process_instance_id=instance_id)
    assert values["finance_decision"] == "Late"
    assert values["proceeded"] is True


def test_a_joining_gateway_without_a_condition_cannot_be_published():
    from m8flow_backend.errors import ApiError

    start = SOURCE.index("<bpmn:activationCondition")
    end = SOURCE.index("</bpmn:activationCondition>") + len("</bpmn:activationCondition>")
    with pytest.raises(ApiError, match="Gateway_complex.*activationCondition") as error:
        _publish(new_tenant_id("complex-gateway-no-condition"), SOURCE[:start] + SOURCE[end:])
    assert 400 <= error.value.status_code < 500
