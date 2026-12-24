# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "invoice_approval_poc.bpmn"


def _login_user(client, db_session, *, username: str, groups: list[str], tenant_id: str):
    """Mirrors the shared route-test login helper (v1 'user' role -> task
    claim/complete command grants, needed for a real submit)."""
    from m8flow_core.services.authorization import ensure_v1_role
    from m8flow_backend.identity import import_yaml

    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=groups, tenant_id=tenant_id)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name="user", user_ids=(user.id,))
    import_yaml(db_session, tenant_id=tenant_id)
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def _login_user_without_task_grant(client, db_session, *, username: str, tenant_id: str):
    """A viewer-only user with NO v1 'user' role: no task claim/complete grant
    and no editor/reviewer/':user' group -> denied on the /tasks surface."""
    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(
        db_session, user=user, group_identifiers=[f"{tenant_id}:viewer"], tenant_id=tenant_id
    )
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def _seed_instance(db_session, *, tenant_id: str, initiator_id: int, status: str = "user_input_required"):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    now = int(time.time())
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant_id,
        process_model_identifier="finance/approval",
        process_model_display_name="Approval With Escalation",
        process_initiator_id=initiator_id,
        status=status,
        started_at=datetime.fromtimestamp(now - 100, UTC),
        ended_at=None,
        last_milestone_bpmn_name="Manager Review",
        created_at=datetime.fromtimestamp(now, UTC),
        updated_at=datetime.fromtimestamp(now, UTC),
    )
    db_session.add(instance)
    db_session.flush()
    return instance


def _seed_pending_task(
    db_session,
    *,
    tenant_id: str,
    process_instance_id: int,
    assignee_user_id: int,
    task_title: str = "Review Expense Claim",
    task_name: str = "review_expense_claim",
    created_at: int | None = None,
):
    import uuid

    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.work_item_user import WorkItemUserModel

    now = created_at if created_at is not None else int(time.time())
    instance = db_session.get(ProcessInstanceModel, process_instance_id)
    definition = (
        db_session.get(BpmnProcessDefinitionModel, instance.bpmn_process_definition_id)
        if instance is not None and instance.bpmn_process_definition_id is not None
        else None
    )
    if definition is None:
        definition = BpmnProcessDefinitionModel(
            m8f_tenant_id=tenant_id,
            process_xml_digest=uuid.uuid4().hex,
            bpmn_identifier="Process_1",
            properties_json={},
        )
        db_session.add(definition)
        db_session.flush()
        if instance is not None:
            instance.bpmn_process_definition_id = definition.id
    bpmn_process = BpmnProcessModel(
        m8f_tenant_id=tenant_id,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash=uuid.uuid4().hex,
    )
    db_session.add(bpmn_process)
    db_session.flush()
    task_identifier = task_name
    if db_session.query(TaskDefinitionModel).filter_by(
        m8f_tenant_id=tenant_id,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier=task_identifier,
    ).first() is not None:
        task_identifier = f"{task_name}_{uuid.uuid4().hex[:8]}"
    task_definition = TaskDefinitionModel(
        m8f_tenant_id=tenant_id,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier=task_identifier,
        bpmn_name=task_title,
        typename="User Task",
        properties_json={},
    )
    db_session.add(task_definition)
    db_session.flush()
    runtime_task = TaskModel(
        m8f_tenant_id=tenant_id,
        guid=str(uuid.uuid4()),
        bpmn_process_id=bpmn_process.id,
        process_instance_id=process_instance_id,
        task_definition_id=task_definition.id,
        state="READY",
        properties_json={"lane": "Manager"},
        json_data_hash=uuid.uuid4().hex,
        python_env_data_hash=uuid.uuid4().hex,
    )
    db_session.add(runtime_task)
    db_session.flush()
    task = WorkItemModel(
        m8f_tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        task_guid=runtime_task.guid,
        task_status="READY",
        completed=False,
        created_at=datetime.fromtimestamp(now, UTC),
        updated_at=datetime.fromtimestamp(now, UTC),
    )
    db_session.add(task)
    db_session.flush()
    db_session.add(
        WorkItemUserModel(
            m8f_tenant_id=tenant_id,
            work_item_id=task.id,
            user_id=assignee_user_id,
        )
    )
    db_session.flush()
    return task


# --------------------------------------------------------------------------
# List
# --------------------------------------------------------------------------


def test_editor_lists_own_pending_tasks_with_projected_fields(client, db_session):
    # This integration test exercises a role that is allowed into the inbox;
    # Editor is covered separately as denied below.
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    task = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/task-review", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["pagination"] == {"page": 1, "per_page": 20, "total": 1}
    row = body["results"][0]
    assert row["id"] == task.id
    assert row["task_title"] == "Review Expense Claim"
    assert row["task_name"] == "review_expense_claim"
    assert row["process_model_display_name"] == "Approval With Escalation"
    assert row["process_instance_id"] == instance.id
    assert row["submitted_by"] == "reviewer"
    assert row["status"] == "READY"
    assert row["tenant_name"] == "t1"


def test_task_review_list_uses_normalized_work_item_state(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer-normalized", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    task = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
    )

    task.task_status = "CLAIMED"
    task.created_at = datetime.fromtimestamp(1_700_000_000, UTC)
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/task-review", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    row = response.get_json()["results"][0]
    assert row["status"] == "CLAIMED"
    assert row["created_at"] == "2023-11-14T22:13:20+00:00"


def test_list_is_tenant_isolated(client, db_session):
    user1, token1 = _login_user(
        client, db_session, username="reviewer-t1", groups=["t1:reviewer"], tenant_id="t1"
    )
    user2, _token2 = _login_user(
        client, db_session, username="reviewer-t2", groups=["t2:reviewer"], tenant_id="t2"
    )
    inst1 = _seed_instance(db_session, tenant_id="t1", initiator_id=user1.id)
    inst2 = _seed_instance(db_session, tenant_id="t2", initiator_id=user2.id)
    mine = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=inst1.id, assignee_user_id=user1.id
    )
    _seed_pending_task(
        db_session, tenant_id="t2", process_instance_id=inst2.id, assignee_user_id=user2.id
    )
    db_session.commit()

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    response = client.get(
        "/v1.0/m8flow/task-review", headers={"Authorization": f"Bearer {token1}"}
    )
    assert response.status_code == 200
    assert [r["id"] for r in response.get_json()["results"]] == [mine.id]


def test_list_only_own_assignments(client, db_session):
    reviewer, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    other, _ = _login_user(
        client, db_session, username="other-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=reviewer.id)
    mine = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=reviewer.id,
        task_title="Mine",
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=other.id,
        task_title="Theirs",
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/task-review", headers={"Authorization": f"Bearer {token}"}
    )
    assert [r["id"] for r in response.get_json()["results"]] == [mine.id]


def test_list_pagination(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    for i in range(3):
        _seed_pending_task(
            db_session,
            tenant_id="t1",
            process_instance_id=instance.id,
            assignee_user_id=user.id,
            task_title=f"Task {i}",
            created_at=1_700_000_000 + i,
        )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    page1 = client.get("/v1.0/m8flow/task-review?per_page=2&page=1", headers=headers).get_json()
    assert page1["pagination"] == {"page": 1, "per_page": 2, "total": 3}
    assert len(page1["results"]) == 2

    page2 = client.get("/v1.0/m8flow/task-review?per_page=2&page=2", headers=headers).get_json()
    assert page2["pagination"] == {"page": 2, "per_page": 2, "total": 3}
    assert len(page2["results"]) == 1


def test_list_pagination_reaches_tasks_past_the_first_fifty(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    for i in range(60):
        _seed_pending_task(
            db_session,
            tenant_id="t1",
            process_instance_id=instance.id,
            assignee_user_id=user.id,
            task_title=f"Task {i}",
            created_at=1_700_000_000 + i,
        )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    page3 = client.get(
        "/v1.0/m8flow/task-review?per_page=25&page=3&sort=oldest", headers=headers
    ).get_json()
    assert page3["pagination"] == {"page": 3, "per_page": 25, "total": 60}
    assert [row["task_title"] for row in page3["results"]] == [f"Task {i}" for i in range(50, 60)]

    page1 = client.get("/v1.0/m8flow/task-review?per_page=100", headers=headers).get_json()
    assert page1["pagination"]["total"] == 60
    assert len(page1["results"]) == 60


def test_list_sorts_newest_first_by_default_and_oldest_on_request(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    # Ids ascend with insert order; created_at deliberately does not.
    middle = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id,
        assignee_user_id=user.id, created_at=1_700_000_100,
    )
    newest = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id,
        assignee_user_id=user.id, created_at=1_700_000_200,
    )
    oldest = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id,
        assignee_user_id=user.id, created_at=1_700_000_000,
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    default = client.get("/v1.0/m8flow/task-review", headers=headers).get_json()
    assert [r["id"] for r in default["results"]] == [newest.id, middle.id, oldest.id]

    asc = client.get("/v1.0/m8flow/task-review?sort=oldest", headers=headers).get_json()
    assert [r["id"] for r in asc["results"]] == [oldest.id, middle.id, newest.id]


def test_list_denied_caller_gets_forbidden(client, db_session):
    """A caller without the dedicated inbox permission is denied."""
    user, token = _login_user_without_task_grant(
        client, db_session, username="viewer", tenant_id="t1"
    )
    response = client.get(
        "/v1.0/m8flow/task-review", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403


def test_editor_has_no_task_review_inbox_but_opens_tasks_assigned_to_them(client, db_session):
    """The Task Review inbox stays reviewer-facing, but an editor opens
    and submits the tasks assigned to them -- the instance page's Go."""
    from m8flow_backend.identity import import_yaml

    editor, token = _login_user(
        client, db_session, username="editor-task-review", groups=["t1:editor"], tenant_id="t1"
    )
    reviewer, _reviewer_token = _login_user(
        client, db_session, username="reviewer-task-review", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=editor.id)
    mine = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=editor.id
    )
    theirs = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=reviewer.id
    )
    import_yaml(db_session, tenant_id="t1")
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/v1.0/tasks", headers=headers).status_code == 200
    assert client.get("/v1.0/m8flow/task-review", headers=headers).status_code == 403
    assert client.get(f"/v1.0/m8flow/task-review/{mine.id}", headers=headers).status_code == 200
    assert client.get(f"/v1.0/m8flow/task-review/{theirs.id}", headers=headers).status_code == 404

    # Completed tasks stay open to their assignee, matching instance visibility
    #; completion never opens someone else's task.
    mine.completed = True
    theirs.completed = True
    db_session.commit()
    completed = client.get(f"/v1.0/m8flow/task-review/{mine.id}", headers=headers)
    assert completed.status_code == 200
    assert completed.get_json()["task"]["completed"] is True
    assert client.get(f"/v1.0/m8flow/task-review/{theirs.id}", headers=headers).status_code == 404

    checked = client.post(
        "/v1.0/permissions-check",
        json={
            "requests_to_check": {
                "/m8flow/task-review-access": ["GET"],
                "/m8flow/task-review-access/{id}/submit": ["POST"],
            }
        },
        headers=headers,
    )
    results = checked.get_json()["results"]
    assert results["/m8flow/task-review-access"]["GET"] is False
    assert results["/m8flow/task-review-access/{id}/submit"]["POST"] is True


@pytest.mark.parametrize(
    ("username", "groups", "expected_status", "expected_permission", "expected_task_permission"),
    [
        ("reviewer-route-check", ["t1:reviewer"], 200, True, True),
        ("editor-route-check", ["t1:editor"], 403, False, True),
        ("super-admin-route-check", ["super-admin"], 200, True, True),
    ],
)
def test_task_review_permission_check_alias_matches_route_access(
    client, db_session, username, groups, expected_status, expected_permission, expected_task_permission
):
    _user, token = _login_user(
        client, db_session, username=username, groups=groups, tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}

    checked = client.post(
        "/v1.0/permissions-check",
        json={
            "requests_to_check": {
                "/m8flow/task-review": ["GET"],
                "/m8flow/task-review/": ["GET"],
                "/m8flow/task-review-access": ["GET"],
                "/m8flow/task-review-access/": ["GET"],
                "/m8flow/task-review/{id}": ["GET"],
                "/m8flow/task-review/{id}/": ["GET"],
                "/m8flow/task-review-access/{id}": ["GET"],
                "/m8flow/task-review-access/{id}/": ["GET"],
                "/m8flow/task-review/{id}/submit": ["POST"],
                "/m8flow/task-review/{id}/submit/": ["POST"],
                "/m8flow/task-review-access/{id}/submit": ["POST"],
                "/m8flow/task-review-access/{id}/submit/": ["POST"],
            }
        },
        headers=headers,
    )
    assert checked.status_code == 200
    results = checked.get_json()["results"]
    assert results["/m8flow/task-review"]["GET"] is expected_permission
    assert results["/m8flow/task-review/"]["GET"] is expected_permission
    assert results["/m8flow/task-review-access"]["GET"] is expected_permission
    assert results["/m8flow/task-review-access/"]["GET"] is expected_permission
    assert results["/m8flow/task-review/{id}"]["GET"] is expected_task_permission
    assert results["/m8flow/task-review/{id}/"]["GET"] is expected_task_permission
    assert results["/m8flow/task-review-access/{id}"]["GET"] is expected_task_permission
    assert results["/m8flow/task-review-access/{id}/"]["GET"] is expected_task_permission
    submit_expected = results["/m8flow/task-review-access/{id}/submit"]["POST"]
    assert results["/m8flow/task-review/{id}/submit"]["POST"] is submit_expected
    assert results["/m8flow/task-review/{id}/submit/"]["POST"] is submit_expected
    assert results["/m8flow/task-review-access/{id}/submit/"]["POST"] is submit_expected
    if username == "super-admin-route-check":
        assert submit_expected is False

    route_response = client.get("/v1.0/m8flow/task-review", headers=headers)
    assert route_response.status_code == expected_status
    assert (route_response.status_code == 200) is expected_permission


def test_super_admin_sees_all_tenants_and_tenant_id_override(client, db_session):
    from m8flow_core.services.authorization import ensure_v1_role

    user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", name="Tenant Two", slug="t2")
    ensure_v1_role(db_session, tenant_id="t2", role_name="user", user_ids=(user.id,))
    inst1 = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    inst2 = _seed_instance(db_session, tenant_id="t2", initiator_id=user.id)
    t1_task = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=inst1.id, assignee_user_id=user.id
    )
    t2_task = _seed_pending_task(
        db_session, tenant_id="t2", process_instance_id=inst2.id, assignee_user_id=user.id
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    all_tenants = client.get("/v1.0/m8flow/task-review", headers=headers)
    assert {r["id"] for r in all_tenants.get_json()["results"]} == {t1_task.id, t2_task.id}

    scoped = client.get("/v1.0/m8flow/task-review?tenantId=t2", headers=headers)
    scoped_rows = scoped.get_json()["results"]
    assert [r["id"] for r in scoped_rows] == [t2_task.id]
    assert scoped_rows[0]["tenant_name"] == "Tenant Two"

    checked = client.post(
        "/v1.0/permissions-check",
        json={
            "requests_to_check": {
                "/m8flow/task-review-access": ["GET"],
                "/m8flow/task-review-access/{id}": ["GET"],
                "/m8flow/task-review-access/{id}/submit": ["POST"],
            }
        },
        headers=headers,
    )
    results = checked.get_json()["results"]
    assert results["/m8flow/task-review-access"]["GET"] is True
    assert results["/m8flow/task-review-access/{id}"]["GET"] is True
    assert results["/m8flow/task-review-access/{id}/submit"]["POST"] is False


def test_super_admin_assignment_filters_apply_before_pagination(client, db_session):
    admin, token = _login_user(
        client, db_session, username="admin-paged-assignment", groups=["super-admin"], tenant_id="t1"
    )
    reviewer, _ = _login_user(
        client, db_session, username="reviewer-paged-assignment", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=admin.id)
    tasks = []
    for owner in (admin.id, None, reviewer.id, admin.id, None):
        task = _seed_pending_task(
            db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=reviewer.id,
        )
        task.actual_owner_id = owner
        tasks.append(task)
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    for assignment, expected in (("mine", [tasks[0].id, tasks[3].id]),
                                 ("unassigned", [tasks[1].id, tasks[4].id])):
        for page, expected_id in enumerate(expected, start=1):
            response = client.get(
                f"/v1.0/m8flow/task-review?assignment={assignment}&per_page=1&page={page}&sort=oldest",
                headers=headers,
            )
            assert response.status_code == 200, response.get_json()
            body = response.get_json()
            assert body["pagination"] == {"page": page, "per_page": 1, "total": 2}
            assert [row["id"] for row in body["results"]] == [expected_id]


def test_super_admin_cannot_submit_task_review(client, db_session):
    user, token = _login_user(
        client, db_session, username="super-admin-submit", groups=["super-admin"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    task = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"comment": "super-admin submission is not allowed"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403

    db_session.refresh(task)
    assert task.completed is False


def _seed_finance_queue(client, db_session, monkeypatch):
    """Finance-lane task assigned to asha (candidate) and ravi; tenant_admin is a
    tenant-admin in the Finance group; administrator is super-admin."""
    from types import SimpleNamespace

    from m8flow_backend.identity import sync_lane_groups
    from m8flow_backend.integrations.auth.base.models import Group, User
    from m8flow_backend.workflow import task_assignment
    from m8flow_core import api
    from m8flow_core.models.work_item_user import WorkItemUserModel
    from m8flow_core.services.authorization import grant_permission_to_user

    tenant_id = "tenant-finance"
    users, headers = {}, {}
    for name, role in (
        ("asha", "reviewer"), ("ravi", "reviewer"), ("auditor", "viewer"),
        ("supervisor", "reviewer"), ("other_admin", "tenant-admin"),
        ("tenant_admin", "tenant-admin"), ("administrator", "super-admin"),
    ):
        if name == "auditor":
            user, token = _login_user_without_task_grant(
                client, db_session, username=name, tenant_id=tenant_id
            )
        else:
            group = role if role == "super-admin" else f"{tenant_id}:{role}"
            user, token = _login_user(client, db_session, username=name, groups=[group], tenant_id=tenant_id)
        users[name], headers[name] = user, {"Authorization": f"Bearer {token}"}
    for name in ("asha", "ravi", "tenant_admin", "supervisor"):
        sync_lane_groups(db_session, user=users[name], tenant_id=tenant_id, lane_group_identifiers=["Finance"])
    grant_permission_to_user(
        db_session, user_id=users["supervisor"].id, permission="execute",
        command="task.override", resource_type="tenant", resource_id=tenant_id,
    )
    finance, audit = Group("Finance", path="/Finance"), Group("Audit", path="/Audit")
    directory_users = {name: User(name, name) for name in users}
    directory_users["disabled"] = User("disabled", "disabled", enabled=False)
    directory = SimpleNamespace(
        list_members=lambda *, tenant_ref, **kwargs: list(directory_users.values()),
        list_groups=lambda _tenant: [finance, audit],
        list_group_members=lambda group: [
            directory_users[name] for name in (
                ("asha", "ravi", "tenant_admin", "supervisor") if group == finance else ("auditor", "disabled")
            )
        ],
        get_member=lambda *, username, tenant_ref: directory_users[username],
    )
    monkeypatch.setattr(task_assignment, "AuthService", lambda _: SimpleNamespace(directory_admin=directory))
    monkeypatch.setattr(task_assignment, "get_auth_provider", lambda: SimpleNamespace(
        default_issuer_claim=lambda: "https://example.test/realms/m8flow",
    ))
    instance = _seed_instance(db_session, tenant_id=tenant_id, initiator_id=users["asha"].id)
    item = _seed_pending_task(
        db_session, tenant_id=tenant_id, process_instance_id=instance.id, assignee_user_id=users["asha"].id,
    )
    item.lane_assignment_id = api.resolve_lane_assignment_id("Finance", tenant_id=tenant_id)
    db_session.add(WorkItemUserModel(
        m8f_tenant_id=tenant_id, work_item_id=item.id, user_id=users["ravi"].id,
    ))
    db_session.commit()
    return tenant_id, users, headers, item


def _can(client, headers, method, target):
    checked = client.post(
        "/v1.0/permissions-check", headers=headers, json={"requests_to_check": {target: [method]}},
    )
    return checked.get_json()["results"][target][method]


@pytest.mark.parametrize("version", ("v1.0", "v2.0"))
def test_task_assignment_routes_enforce_group_boundary_and_preserve_queue(client, db_session, monkeypatch, version):
    tenant_id, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    task_url = f"/{version}/m8flow/task-review/{item.id}"
    v2_detail = client.get(f"/v2.0/m8flow/task-review/{item.id}", headers=headers["asha"])
    assert v2_detail.status_code == 200
    assert v2_detail.get_json()["task"]["claimed_at"] is None
    assert _can(client, headers["asha"], "POST", f"/m8flow/task-review/{item.id}/claim") is True
    claimed = client.post(f"{task_url}/claim", headers=headers["asha"], json={})
    assert claimed.status_code == 200, claimed.get_json()
    assert claimed.get_json()["claimed_at"]
    unassigned = client.get("/v1.0/m8flow/task-review?assignment=unassigned", headers=headers["ravi"])
    assert unassigned.get_json()["results"] == []
    assert unassigned.get_json()["can_manage_assignments"] is False
    mine = client.get("/v1.0/m8flow/task-review?assignment=mine", headers=headers["asha"])
    assert mine.get_json()["results"][0]["assigned_to_me"] is True
    assert _can(client, headers["ravi"], "POST", f"{task_url}/claim") is False
    for action in ("claim", "submit"):
        conflict = client.post(f"{task_url}/{action}", headers=headers["ravi"], json={})
        assert conflict.status_code == 409, conflict.get_json()
        assert conflict.get_json()["error_code"] == "invalid_state"
        assert conflict.get_json()["message"] == "Task is already claimed by another user"
    assert client.post(f"{task_url}/claim", headers=headers["auditor"], json={}).status_code == 403
    db_session.refresh(item)
    assert item.actual_owner_id == users["asha"].id
    assert not item.completed
    assert client.post(f"{task_url}/submit-claimed", headers=headers["ravi"], json={}).status_code == 403
    assert _can(client, headers["asha"], "POST", f"{task_url}/unclaim") is True
    assert _can(client, headers["asha"], "POST", f"{task_url}/submit-claimed") is True
    # Admins can't complete someone else's claim; they take over first.
    for name in ("tenant_admin", "administrator"):
        assert _can(client, headers[name], "POST", f"{task_url}/submit-claimed") is False
        assert client.post(f"{task_url}/submit-claimed", headers=headers[name], json={}).status_code == 403
    to_ravi = {"group": "/Finance", "username": "ravi", "subject": "ravi", "comment": "Coverage"}
    for name in ("asha", "ravi", "supervisor"):
        assert _can(client, headers[name], "GET", f"{task_url}/assignees") is False
        assert client.get(f"{task_url}/assignees", headers=headers[name]).status_code == 403
        assert _can(client, headers[name], "POST", f"{task_url}/reassign") is False
        assert client.post(f"{task_url}/reassign", headers=headers[name], json=to_ravi).status_code == 403
    assert _can(client, headers["supervisor"], "POST", f"{task_url}/take-over") is True
    assert _can(client, headers["other_admin"], "POST", f"{task_url}/take-over") is False
    assert _can(client, headers["other_admin"], "GET", f"{task_url}/assignees") is True
    eligible = client.get(f"{task_url}/assignees", headers=headers["other_admin"])
    assert {group["name"] for group in eligible.get_json()["groups"]} == {"Finance", "Audit", "All tenant members"}
    assert client.post(
        f"{task_url}/reassign", headers=headers["other_admin"], json=to_ravi,
    ).status_code == 200
    cross_group = {"group": "/Audit", "username": "auditor", "subject": "auditor"}
    for name in ("asha", "ravi"):
        assert client.post(
            f"{task_url}/reassign", headers=headers[name], json=cross_group,
        ).status_code == 403
    assert _can(client, headers["asha"], "POST", f"/m8flow/task-review/{item.id}/take-over") is False
    assert _can(client, headers["tenant_admin"], "POST", f"/m8flow/task-review/{item.id}/take-over") is True
    taken = client.post(f"{task_url}/take-over", headers=headers["tenant_admin"], json={})
    assert taken.status_code == 200, taken.get_json()
    assert taken.get_json()["assigned_to_me"] is True
    assert _can(client, headers["tenant_admin"], "POST", f"{task_url}/submit-claimed") is True
    assert _can(client, headers["tenant_admin"], "POST", f"{task_url}/reassign") is False
    assert _can(client, headers["tenant_admin"], "GET", f"{task_url}/assignees") is False
    assert client.post(f"{task_url}/reassign", headers=headers["tenant_admin"], json=to_ravi).status_code == 403
    assert client.post(
        f"{task_url}/reassign", headers=headers["administrator"],
        json={**cross_group, "username": "disabled", "subject": "disabled"},
    ).status_code == 403
    reassigned = client.post(f"{task_url}/reassign", headers=headers["other_admin"], json=cross_group)
    assert reassigned.status_code == 200, reassigned.get_json()
    assert client.post(f"{task_url}/submit-claimed", headers=headers["ravi"], json={}).status_code == 403
    direct_task = client.get(task_url, headers=headers["auditor"])
    assert direct_task.status_code == 200, direct_task.get_json()
    assert direct_task.get_json()["task"]["assigned_to_me"] is True
    assert [row["event_type"] for row in direct_task.get_json()["activity"]] == [
        "task_claimed", "task_reassigned", "task_taken_over", "task_reassigned",
    ]
    assert client.post(f"{task_url}/unclaim", headers=headers["auditor"], json={}).status_code == 200
    returned = client.get("/v1.0/m8flow/task-review?assignment=unassigned", headers=headers["ravi"])
    assert [row["id"] for row in returned.get_json()["results"]] == [item.id]
    assert client.post(f"{task_url}/claim", headers=headers["ravi"], json={}).status_code == 200

    ensure_tenant(db_session, tenant_id="tenant-other", slug="tenant-other")
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "tenant-other")
    assert client.post(
        f"{task_url}/reassign", headers=headers["administrator"], json=cross_group,
    ).status_code == 403
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    assert client.post(
        f"{task_url}/reassign", headers=headers["administrator"], json=cross_group,
    ).status_code == 200
    completed = client.post(f"{task_url}/submit-claimed", headers=headers["auditor"], json={})
    assert completed.status_code == 200, completed.get_json()
    db_session.refresh(item)
    assert item.completed and item.completed_by_user_id == users["auditor"].id


def test_tenant_admin_assigns_unclaimed_task_without_claiming(client, db_session, monkeypatch):
    _, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    target = f"/m8flow/task-review/{item.id}/reassign"
    to_ravi = {"group": "/Finance", "username": "ravi", "subject": "ravi", "comment": "Please cover"}

    # A reviewer must claim first; they cannot push an unclaimed task onto a colleague.
    assert _can(client, headers["asha"], "POST", target) is False
    assert client.post(f"{task_url}/reassign", headers=headers["asha"], json=to_ravi).status_code == 403
    assert client.get("/v1.0/m8flow/task-review?assignment=team", headers=headers["asha"]).status_code == 403

    team = client.get("/v1.0/m8flow/task-review?assignment=team", headers=headers["tenant_admin"])
    assert team.status_code == 200, team.get_json()
    assert team.get_json()["can_manage_assignments"] is True
    assert [row["id"] for row in team.get_json()["results"]] == [item.id]
    assert client.get(task_url, headers=headers["tenant_admin"]).status_code == 200
    assert _can(client, headers["tenant_admin"], "POST", target) is True
    assert _can(client, headers["tenant_admin"], "POST", f"/m8flow/task-review/{item.id}/take-over") is False
    reassigned = client.post(f"{task_url}/reassign", headers=headers["tenant_admin"], json=to_ravi)
    assert reassigned.status_code == 200, reassigned.get_json()
    assert reassigned.get_json()["claimed_at"]
    db_session.refresh(item)
    assert item.actual_owner_id == users["ravi"].id

    activity = client.get(task_url, headers=headers["ravi"]).get_json()["activity"]
    assert [row["event_type"] for row in activity] == ["task_reassigned"]
    assert activity[0]["assignment"]["from_name"] is None
    assert activity[0]["assignment"]["comment"] == "Please cover"
    # The new owner can work and release their own claim.
    assert _can(client, headers["ravi"], "POST", f"{task_url}/submit-claimed") is True
    assert client.post(f"{task_url}/unclaim", headers=headers["ravi"], json={}).status_code == 200
    # Shared-realm non-admin regression.
    for name in ("asha", "ravi"):
        assert client.get("/v1.0/onboarding", headers=headers[name]).status_code == 200
        assert client.get("/v1.0/tasks", headers=headers[name]).status_code == 200


def test_tenant_admin_returns_claimed_task_to_queue_in_one_step(client, db_session, monkeypatch):
    _, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    assert client.post(f"{task_url}/claim", headers=headers["asha"], json={}).status_code == 200

    # The current assignee is marked in the Reassign picker.
    picker = client.get(f"{task_url}/assignees", headers=headers["other_admin"])
    assert picker.status_code == 200, picker.get_json()
    current = {user["username"]: user["current"] for user in picker.get_json()["users"]}
    assert current["asha"] is True and current["ravi"] is False

    # Fellow candidates and admins outside the task group cannot release the claim.
    for name in ("ravi", "other_admin"):
        assert _can(client, headers[name], "POST", f"{task_url}/unclaim") is False
        assert client.post(f"{task_url}/unclaim", headers=headers[name], json={}).status_code == 403
    db_session.refresh(item)
    assert item.actual_owner_id == users["asha"].id

    assert _can(client, headers["tenant_admin"], "POST", f"{task_url}/unclaim") is True
    returned = client.post(f"{task_url}/unclaim", headers=headers["tenant_admin"], json={})
    assert returned.status_code == 200, returned.get_json()
    assert returned.get_json()["assigned_to"] is None
    db_session.refresh(item)
    assert item.actual_owner_id is None and item.task_status == "READY"

    activity = client.get(task_url, headers=headers["ravi"]).get_json()["activity"]
    assert [row["event_type"] for row in activity] == ["task_claimed", "task_unclaimed"]
    assert activity[-1]["actor_name"] == "tenant_admin"
    assert activity[-1]["assignment"]["from_name"] == "asha"
    assert activity[-1]["assignment"]["to_name"] is None
    for name in ("asha", "ravi"):
        assert client.get("/v1.0/onboarding", headers=headers[name]).status_code == 200
        assert client.get("/v1.0/tasks", headers=headers[name]).status_code == 200


def test_current_owner_respects_command_denies_in_permission_checks_and_routes(client, db_session, monkeypatch):
    from m8flow_core.services.authorization import grant_permission_to_user

    _, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    task_url = f"/v2.0/m8flow/task-review/{item.id}"
    reviewer = headers["asha"]
    assert client.post(f"{task_url}/claim", headers=reviewer, json={}).status_code == 200
    for command in ("task.unclaim", "task.complete"):
        grant_permission_to_user(
            db_session, user_id=users["asha"].id, permission="execute", command=command,
            resource_type="task", resource_id=item.task_guid, grant_type="deny",
        )
    db_session.commit()

    for action in ("unclaim", "submit-claimed"):
        url = f"{task_url}/{action}"
        assert _can(client, reviewer, "POST", url) is False
        assert client.post(url, headers=reviewer, json={}).status_code == 403
    db_session.refresh(item)
    assert item.actual_owner_id == users["asha"].id


# --------------------------------------------------------------------------
# Detail
# --------------------------------------------------------------------------


def test_detail_composite_shape(client, db_session):
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    task = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/task-review/{task.id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    body = response.get_json()
    assert set(body.keys()) == {
        "task", "form", "instructions", "outcomes", "approval_chain", "activity", "instance"
    }
    assert body["instructions"] is None  # no instructionsForEndUser authored

    assert body["task"]["id"] == task.id
    assert body["task"]["task_title"] == "Review Expense Claim"
    assert body["task"]["task_type"] == "User Task"
    assert body["task"]["status"] == "READY"
    assert body["task"]["completed"] is False
    assert body["task"]["bpmn_process_identifier"] == "finance/approval"
    assert body["task"]["submitted_by"] == "reviewer"

    assert body["form"] == {"schema": {"type": "object", "properties": {}}, "ui_schema": None, "values": {}}
    assert body["outcomes"] == []  # linear task -> no gateway outcomes
    assert body["activity"] == []

    # approval_chain includes the current human task.
    assert any(entry["is_current"] for entry in body["approval_chain"])

    assert body["instance"]["id"] == instance.id
    assert body["instance"]["status"] == "user_input_required"
    assert body["instance"]["last_milestone_bpmn_name"] == "Manager Review"
    # Reviewers have no process-instance read, so there is no instance page to link.
    assert body["instance"]["detail_path"] is None


def test_detail_links_the_instance_only_when_the_caller_can_open_it(client, db_session):
    """a submitter working a task in someone else's instance can open that
    instance, so it is linked, as is their own; a tenant-wide reader (tenant-admin)
    gets the link on a task of their own."""
    editor, _editor_token = _login_user(
        client, db_session, username="editor-534-link", groups=["t1:editor"], tenant_id="t1"
    )
    admin, admin_token = _login_user(
        client, db_session, username="admin-534-link", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    submitter, submitter_token = _login_user(
        client, db_session, username="submitter-534-link", groups=["t1:submitter"], tenant_id="t1"
    )
    others = _seed_instance(db_session, tenant_id="t1", initiator_id=editor.id)
    own = _seed_instance(db_session, tenant_id="t1", initiator_id=submitter.id)
    task_in_others = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=others.id, assignee_user_id=submitter.id
    )
    task_in_own = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=own.id, assignee_user_id=submitter.id
    )
    admin_task_in_others = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=others.id, assignee_user_id=admin.id
    )
    db_session.commit()

    def detail_path(task_id, token):
        response = client.get(
            f"/v1.0/m8flow/task-review/{task_id}", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        return response.get_json()["instance"]["detail_path"]

    assert detail_path(task_in_others.id, submitter_token) == f"/process-instances/{others.id}"
    assert detail_path(task_in_own.id, submitter_token) == f"/process-instances/{own.id}"
    assert detail_path(admin_task_in_others.id, admin_token) == f"/process-instances/{others.id}"
    assert client.get(
        f"/v1.0/m8flow/process-instances/{others.id}", headers={"Authorization": f"Bearer {submitter_token}"}
    ).status_code == 200


def test_bare_task_work_item_route_is_authorized_and_preserves_response_shape(
    client, db_session
):
    """The renamed ``work_item_id`` route remains authorized and keeps the
    response shape used by the task API consumers."""
    user, token = _login_user(
        client, db_session, username="editor-bare-task", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    task = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/tasks/{task.id}", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    body = response.get_json()
    assert set(body) == {"id", "task_title", "task_name", "status", "form_schema", "form", "metadata"}
    assert body["id"] == task.id
    assert body["task_title"] == "Review Expense Claim"
    assert body["status"] == "READY"
    assert body["metadata"] == {}


@pytest.mark.parametrize("role", ["submitter", "reviewer", "tenant-admin"])
def test_inbox_holders_cannot_open_tasks_not_assigned_to_them(client, db_session, role):
    """Holding the Task Review inbox grant does not open other users' tasks by
    URL: the bare task and submit routes 404 for a non-candidate (and the
    detail route too, except for tenant admins), while the caller's own task
    still opens."""
    owner, _owner_token = _login_user(
        client, db_session, username=f"owner-{role}", groups=["t1:reviewer"], tenant_id="t1"
    )
    caller, token = _login_user(
        client, db_session, username=f"caller-{role}", groups=[f"t1:{role}"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=caller.id)
    theirs = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=owner.id
    )
    mine = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=caller.id
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    # Tenant admins manage assignments, so Task Review opens any open tenant task
    # for them (read-only unless they act); everyone else gets 404.
    detail_status = 200 if role == "tenant-admin" else 404
    assert client.get(f"/v1.0/m8flow/task-review/{theirs.id}", headers=headers).status_code == detail_status
    assert client.get(f"/v1.0/tasks/{theirs.id}", headers=headers).status_code == 404
    assert client.post(
        f"/v1.0/m8flow/task-review/{theirs.id}/submit", json={}, headers=headers
    ).status_code == 404
    assert client.get(f"/v1.0/m8flow/task-review/{mine.id}", headers=headers).status_code == 200
    assert client.get(f"/v1.0/tasks/{mine.id}", headers=headers).status_code == 200


def test_bare_task_route_other_tenant_is_404(client, db_session):
    owner, _owner_token = _login_user(
        client, db_session, username="owner-bare-t2", groups=["t2:editor"], tenant_id="t2"
    )
    instance = _seed_instance(db_session, tenant_id="t2", initiator_id=owner.id)
    task = _seed_pending_task(
        db_session, tenant_id="t2", process_instance_id=instance.id, assignee_user_id=owner.id
    )
    db_session.commit()
    _caller, token = _login_user(
        client, db_session, username="caller-bare-t1", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.get(f"/v1.0/tasks/{task.id}", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 404


def test_detail_missing_is_404(client, db_session):
    _user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/task-review/999999", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 404


def test_detail_other_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="reviewer-t2", groups=["t2:reviewer"], tenant_id="t2"
    )
    other_instance = _seed_instance(db_session, tenant_id="t2", initiator_id=user2.id)
    other_task = _seed_pending_task(
        db_session,
        tenant_id="t2",
        process_instance_id=other_instance.id,
        assignee_user_id=user2.id,
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="reviewer-t1", groups=["t1:reviewer"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    response = client.get(
        f"/v1.0/m8flow/task-review/{other_task.id}",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_cannot_open_their_own_task_from_another_tenant(client, db_session):
    """A multi-org editor assigned a task in t2 gets 404 for it while t1 is the
    active tenant: the tenant match runs before the candidate check."""
    editor, _token = _login_user(
        client, db_session, username="editor-multi-org", groups=["t2:editor"], tenant_id="t2"
    )
    instance = _seed_instance(db_session, tenant_id="t2", initiator_id=editor.id)
    task = _seed_pending_task(
        db_session, tenant_id="t2", process_instance_id=instance.id, assignee_user_id=editor.id
    )
    db_session.commit()
    _editor, token = _login_user(
        client, db_session, username="editor-multi-org", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get(f"/v1.0/m8flow/task-review/{task.id}", headers=headers).status_code == 404
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    assert client.get(f"/v1.0/m8flow/task-review/{task.id}", headers=headers).status_code == 200


def test_super_admin_detail_resolves_tenant_from_task(client, db_session):
    """Super-admin has no m8flow_selected_tenant cookie (the sidebar tenant is a
    UI filter), and the inbox lists every tenant's tasks, so opening one must
    resolve the task's own tenant instead of 400 tenant_required."""
    user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", name="Tenant Two", slug="t2")
    instance = _seed_instance(db_session, tenant_id="t2", initiator_id=user.id)
    task = _seed_pending_task(
        db_session, tenant_id="t2", process_instance_id=instance.id, assignee_user_id=user.id
    )
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    headers = {"Authorization": f"Bearer {token}"}

    response = client.get(f"/v1.0/m8flow/task-review/{task.id}", headers=headers)
    assert response.status_code == 200
    body = response.get_json()
    assert body["task"]["id"] == task.id
    # The UI scopes the super-admin's follow-up action calls with this tenant.
    assert body["task"]["tenant_id"] == "t2"
    assert body["instance"]["id"] == instance.id

    # An explicit tenant scope is still honored: the wrong tenant -> 404.
    scoped = client.get(f"/v1.0/m8flow/task-review/{task.id}?tenantId=t1", headers=headers)
    assert scoped.status_code == 404


# --------------------------------------------------------------------------
# Submit
# --------------------------------------------------------------------------


def _start_real_instance(db_session, *, tenant_id, user, xml: str | None = None):
    from m8flow_core.services.authorization import ensure_v1_role

    from m8flow_backend import catalog, workflow

    # Importing a definition (catalog.save) needs process_definition.import,
    # which the v1 'admin' role grants (the 'user' role does not).
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    xml = xml or BPMN.read_text(encoding="utf-8")
    catalog.save(
        db_session, path="invoices/approval", xml=xml, tenant_id=tenant_id, user_id=user.id
    )
    instance = workflow.start(
        db_session,
        tenant_id=tenant_id,
        user_id=user.id,
        process_model_identifier="invoices/approval",
    )
    pending = workflow.list_pending_tasks(db_session, tenant_id=tenant_id, user_id=user.id)
    return instance, pending[0]


@pytest.mark.parametrize("entry_point", ["task-review", "complete", "legacy-form"])
def test_submit_happy_path_advances_instance(client, app, db_session, tmp_path, monkeypatch, entry_point):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    if entry_point == "legacy-form":
        # Exercise the Flask handler separately from the signed-link API.
        client = app.test_client()
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    assert task.id != instance.id
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    if entry_point == "complete":
        claimed = client.put(f"/v1.0/tasks/{task.id}/claim", headers=headers)
        assert claimed.status_code == 200
        path = f"/v1.0/tasks/{task.id}/complete"
    elif entry_point == "legacy-form":
        path = f"/v1.0/m8flow/external-forms/{task.id}/submit"
    else:
        path = f"/v1.0/m8flow/task-review/{task.id}/submit"
    response = client.post(
        path,
        json={"comment": "Looks good, within policy."},
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    if entry_point == "task-review":
        assert body == {
            "process_instance_id": instance.id,
            "process_status": "complete",
            "process_complete": True,
            "message": "Task completed. The process is now complete.",
        }
    else:
        assert body == {"process_instance_id": instance.id, "status": "complete"}


def test_complete_rolls_back_when_process_instance_disappears(client, db_session, tmp_path, monkeypatch):
    from sqlalchemy import delete
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.work_item import WorkItemModel

    from m8flow_backend import workflow

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    original_status = instance.status
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}
    assert client.put(f"/v1.0/tasks/{task.id}/claim", headers=headers).status_code == 200

    execute_command = workflow.api.execute_command

    def complete_without_instance(session, command):
        result = execute_command(session, command)
        if isinstance(command, workflow.api.CompleteTaskCommand):
            session.execute(delete(ProcessInstanceModel).where(ProcessInstanceModel.id == instance.id))
        return result

    monkeypatch.setattr(workflow.api, "execute_command", complete_without_instance)
    response = client.post(f"/v1.0/tasks/{task.id}/complete", headers=headers, json={})

    assert response.status_code == 404, response.get_json()
    assert response.get_json()["error_code"] == "not_found"
    db_session.refresh(instance)
    assert instance.status == original_status
    assert db_session.get(WorkItemModel, task.id).completed is False


_MANUAL_TASK_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="http://m8flow.example/bpmn">
  <bpmn:process id="manual_step" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:manualTask id="sign" name="Sign Form">
      <bpmn:extensionElements>
        <spiffworkflow:instructionsForEndUser>Sign the paper form
and hand it to HR.</spiffworkflow:instructionsForEndUser>
      </bpmn:extensionElements>
    </bpmn:manualTask>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="sign" />
    <bpmn:sequenceFlow id="f2" sourceRef="sign" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_manual_task_returns_instructions_and_continues_with_empty_body(
    client, db_session, tmp_path, monkeypatch
):
    """A Manual Task exposes its authored instructions verbatim on the detail
    payload, and an empty submit (the designer's Continue) advances the instance."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_real_instance(
        db_session, tenant_id="t1", user=user, xml=_MANUAL_TASK_BPMN
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    detail = client.get(f"/v1.0/m8flow/task-review/{task.id}", headers=headers)
    assert detail.status_code == 200
    body = detail.get_json()
    assert body["task"]["task_type"] == "ManualTask"
    assert body["instructions"] == "Sign the paper form\nand hand it to HR."

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit", json={}, headers=headers
    )
    assert response.status_code == 200
    assert response.get_json()["process_instance_id"] == instance.id
    assert response.get_json()["process_complete"] is True


_FORM_NONE_TASK_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="http://m8flow.example/bpmn">
  <bpmn:process id="form_step" isExecutable="true">
    <bpmn:startEvent id="start" />
    <bpmn:task id="fill" name="Fill Form">
      <bpmn:extensionElements>
        <spiffworkflow:properties>
          <spiffworkflow:property name="formJsonSchemaFilename" value="fill-schema.json" />
        </spiffworkflow:properties>
      </bpmn:extensionElements>
    </bpmn:task>
    <bpmn:endEvent id="end" />
    <bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fill" />
    <bpmn:sequenceFlow id="f2" sourceRef="fill" targetRef="end" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_submit_rejects_missing_required_form_fields(client, db_session, tmp_path, monkeypatch):
    """A form-backed generic task (NoneTask) can't be completed with an empty
    body when its schema has required fields; supplying them completes it."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_real_instance(
        db_session, tenant_id="t1", user=user, xml=_FORM_NONE_TASK_BPMN
    )
    db_session.commit()
    schema = {"type": "object", "required": ["amount"], "properties": {"amount": {"type": "number"}}}
    schema_path = tmp_path / "t1" / task.bpmn_process_identifier / "fill-schema.json"
    schema_path.parent.mkdir(parents=True, exist_ok=True)
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    headers = {"Authorization": f"Bearer {token}"}
    url = f"/v1.0/m8flow/task-review/{task.id}/submit"

    rejected = client.post(url, json={}, headers=headers)
    assert rejected.status_code == 400
    assert "missing_required_fields" in rejected.text
    assert "amount" in rejected.text
    # The 400 rolls back the claim made just before the field check.
    db_session.refresh(task)
    assert task.actual_owner_id is None

    # A submitter who isn't assigned gets 404 (not their task), not a 400 naming fields.
    _other, other_token = _login_user(
        client, db_session, username="other", groups=["t1:submitter"], tenant_id="t1"
    )
    stranger = client.post(url, json={}, headers={"Authorization": f"Bearer {other_token}"})
    assert stranger.status_code == 404
    assert "amount" not in stranger.text

    accepted = client.post(url, json={"amount": 5}, headers=headers)
    assert accepted.status_code == 200
    assert accepted.get_json()["process_instance_id"] == instance.id

    # Completed task -> 409, without re-checking the form.
    again = client.post(url, json={}, headers=headers)
    assert again.status_code == 409


def test_submit_forwards_all_form_fields(client, db_session, tmp_path, monkeypatch):
    """The whole submitted form (its schema fields + the reserved `outcome`) is
    forwarded as task_payload, not just outcome/comment; null values dropped."""
    from sqlalchemy import select

    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"reason": "Client renewal trip", "amount": 842.5, "outcome": "approve", "unset": None},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200

    rows = db_session.scalars(
        select(ProcessInstanceMetadataModel).where(
            ProcessInstanceMetadataModel.process_instance_id == instance.id,
            ProcessInstanceMetadataModel.m8f_tenant_id == "t1",
        )
    ).all()
    keys = {row.key for row in rows}
    assert {"reason", "amount", "outcome"}.issubset(keys)
    assert "unset" not in keys  # null values are dropped


def test_submit_already_completed_is_conflict(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    _instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    first = client.post(f"/v1.0/m8flow/task-review/{task.id}/submit", json={}, headers=headers)
    assert first.status_code == 200

    second = client.post(f"/v1.0/m8flow/task-review/{task.id}/submit", json={}, headers=headers)
    assert second.status_code == 409


def test_submit_on_suspended_instance_is_conflict(client, db_session, tmp_path, monkeypatch):
    from m8flow_backend import workflow

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    db_session.commit()
    workflow.suspend_instance(
        db_session, tenant_id="t1", process_instance_id=instance.id, user_id=user.id
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"comment": "should not land"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    db_session.refresh(instance)
    assert instance.status == "suspended"
    db_session.refresh(task)
    assert task.completed is False


def test_submit_forbidden_is_403(client, db_session):
    _user, token = _login_user_without_task_grant(
        client, db_session, username="viewer", tenant_id="t1"
    )
    db_session.commit()

    response = client.post(
        "/v1.0/m8flow/task-review/123/submit",
        json={"comment": "no"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


def test_submit_editor_completes_task_assigned_to_them(client, db_session, tmp_path, monkeypatch):
    """an editor who starts a lane-less process completes its first task."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    instance, task = _start_real_instance(db_session, tenant_id="t1", user=user)
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"comment": "Done."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json()["process_instance_id"] == instance.id


def test_submit_editor_cannot_submit_someone_elses_task(client, db_session, monkeypatch):
    """The submit route itself refuses an editor a task not assigned to them (404,
    like GET), so the editor grant does not rest only on core's assignment check."""
    from m8flow_backend import human_task

    editor, token = _login_user(
        client, db_session, username="editor-submit-other", groups=["t1:editor"], tenant_id="t1"
    )
    reviewer, _reviewer_token = _login_user(
        client, db_session, username="reviewer-submit-other", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=editor.id)
    theirs = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=reviewer.id
    )
    db_session.commit()
    # Stand-in for a core that no longer checks assignment: it must never be reached.
    submitted = []
    monkeypatch.setattr(human_task, "submit_external_form", lambda *_a, **kw: submitted.append(kw))

    response = client.post(
        f"/v1.0/m8flow/task-review/{theirs.id}/submit",
        json={"comment": "x"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404
    assert submitted == []


HTTP_THEN_APPROVAL_BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "approval_then_http.bpmn"


def _start_http_followup_instance(db_session, *, tenant_id, user, xml: str | None = None):
    from m8flow_core.services.authorization import ensure_v1_role

    from m8flow_backend import catalog, workflow

    ensure_v1_role(db_session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    catalog.save(
        db_session,
        path="http/approval",
        xml=(xml or HTTP_THEN_APPROVAL_BPMN.read_text(encoding="utf-8")),
        tenant_id=tenant_id,
        user_id=user.id,
    )
    instance = workflow.start(
        db_session,
        tenant_id=tenant_id,
        user_id=user.id,
        process_model_identifier="http/approval",
    )
    pending = workflow.list_pending_tasks(db_session, tenant_id=tenant_id, user_id=user.id)
    return instance, pending[0]


def test_submit_unquoted_http_url_runs_the_connector(
    client, db_session, tmp_path, monkeypatch
):
    """The properties panel stores URL params unquoted. Submit must still POST."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    posts: list[tuple[str, dict]] = []

    class _Stub(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps(
                [
                    {
                        "id": "http/PostRequestV2",
                        "parameters": [
                            {"id": "url", "type": "str", "required": True},
                            {"id": "data", "type": "any", "required": False},
                        ],
                    }
                ]
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            posts.append((self.path, json.loads(raw.decode("utf-8")) if raw else {}))
            body = json.dumps(
                {
                    "command_response": {
                        "body": {"ok": True},
                        "mimetype": "application/json",
                        "http_status": 200,
                    },
                    "error": None,
                    "command_response_version": 2,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    monkeypatch.setenv("M8FLOW_BACKEND_CONNECTOR_PROXY_URL", f"http://{host}:{port}")
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    try:
        user, token = _login_user(
            client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
        )
        instance, task = _start_http_followup_instance(
            db_session, tenant_id="t1", user=user
        )
        db_session.commit()

        response = client.post(
            f"/v1.0/m8flow/task-review/{task.id}/submit",
            json={"decision": "approved"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200, response.get_json()
        assert posts, "connector proxy never received the PostRequestV2"
        path, payload = posts[-1]
        assert path.rstrip("/").endswith("PostRequestV2")
        assert payload["url"] == "https://example.test/hook"
        db_session.refresh(task)
        assert task.completed is True
        db_session.refresh(instance)
        assert instance.status == "complete"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_submit_connector_failure_reports_saved_task_and_error_instance(
    client, db_session, tmp_path, monkeypatch
):
    """A failed next step is reported without rolling back the human submission."""
    from sqlalchemy import select
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    broken = HTTP_THEN_APPROVAL_BPMN.read_text(encoding="utf-8").replace(
        "http/PostRequestV2", "http/NotARealCommand"
    )
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="submitter", groups=["t1:submitter"], tenant_id="t1"
    )
    instance, task = _start_http_followup_instance(
        db_session, tenant_id="t1", user=user, xml=broken
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"decision": "approved"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 500
    error_body = response.get_json()
    assert error_body["error_code"] == "automatic_step_failed"
    assert "task was submitted" in error_body["message"].lower()
    assert error_body["task_submitted"] is True
    assert error_body["automatic_step_error_message"]
    assert error_body["process_instance_id"] == instance.id
    db_session.refresh(task)
    assert task.completed is True
    db_session.refresh(instance)
    assert instance.status == "error"
    completion_events = db_session.scalars(
        select(ProcessInstanceEventModel).where(
            ProcessInstanceEventModel.m8f_tenant_id == "t1",
            ProcessInstanceEventModel.process_instance_id == instance.id,
            ProcessInstanceEventModel.task_guid == task.task_guid,
            ProcessInstanceEventModel.event_type == "task_completed",
        )
    ).all()
    assert len(completion_events) == 1
    from m8flow_backend import workflow

    assert (
        workflow._record_task_completed_event_if_missing(
            db_session,
            tenant_id="t1",
            process_instance_id=instance.id,
            task_guid=task.task_guid,
            user_id=user.id,
        )
        is False
    )
    assert len(
        db_session.scalars(
            select(ProcessInstanceEventModel).where(
                ProcessInstanceEventModel.m8f_tenant_id == "t1",
                ProcessInstanceEventModel.process_instance_id == instance.id,
                ProcessInstanceEventModel.task_guid == task.task_guid,
                ProcessInstanceEventModel.event_type == "task_completed",
            )
        ).all()
    ) == 1

    # A new request for this completed work item is rejected by the normal
    # claim path instead of running the automatic step a second time.
    retry_response = client.post(
        f"/v1.0/m8flow/task-review/{task.id}/submit",
        json={"decision": "approved"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert retry_response.status_code == 409
    assert retry_response.get_json()["error_code"] == "invalid_state"
    assert len(
        db_session.scalars(
            select(ProcessInstanceEventModel).where(
                ProcessInstanceEventModel.m8f_tenant_id == "t1",
                ProcessInstanceEventModel.process_instance_id == instance.id,
                ProcessInstanceEventModel.task_guid == task.task_guid,
                ProcessInstanceEventModel.event_type == "task_completed",
            )
        ).all()
    ) == 1


# --------------------------------------------------------------------------
# AGENTS.md shared-realm regression (non-admin user, incl. multi-org)
# --------------------------------------------------------------------------


def test_reviewer_regression_onboarding_and_tasks_multi_org(client, db_session):
    from m8flow_core.services.authorization import ensure_v1_role

    user, token = _login_user(
        client, db_session, username="reviewer", groups=["org-a:reviewer"], tenant_id="org-a"
    )
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200

    # Reviewer joins a second organization; protected shared-realm routes must
    # still resolve the active tenant's group grants.
    tenant_b = ensure_tenant(db_session, tenant_id="org-b", slug="org-b")
    ensure_membership(db_session, user, tenant_b)
    sync_groups(db_session, user=user, group_identifiers=["org-b:reviewer"], tenant_id="org-b")
    ensure_v1_role(db_session, tenant_id="org-b", role_name="user", user_ids=(user.id,))
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "org-b")

    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200


def test_v2_search_candidate_scope_states_and_options(client, db_session):
    user, token = _login_user(
        client, db_session, username="search-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    other, _ = _login_user(
        client, db_session, username="other-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    visible = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="visible-review",
    )
    finished = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="finished-review",
    )
    cancelled = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="cancelled-review",
    )
    _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=other.id,
        task_name="private-review",
    )
    visible.actual_owner_id = user.id
    finished.completed = cancelled.completed = True
    finished.task_status = "COMPLETED"
    finished.completed_by_user_id = user.id
    finished.updated_at = datetime(2026, 12, 16, 12, tzinfo=UTC)
    cancelled.task_status = "CANCELLED"
    db_session.commit()

    headers = {"Authorization": f"Bearer {token}"}
    path = "/v2.0/m8flow/task-review/search"
    response = client.post(path, headers=headers, json={
        "tenantId": "ignored-other-tenant", "per_page": 1, "include_filter_options": True,
        "filters": {"state": "all"}, "sort": {"by": "completed_at", "dir": "asc"},
    })
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["pagination"] == {"page": 1, "per_page": 1, "total": 2}
    assert body["results"][0]["id"] == finished.id
    assert body["results"][0]["completed_by_user_id"] == user.id
    assert body["results"][0]["completed_at"] == "2026-12-16T12:00:00+00:00"
    assert {task["id"] for task in body["filter_options"]["tasks"]} == {"visible-review", "finished-review"}

    response = client.post(path, headers=headers, json={
        "filters": {"assignee": "me", "task_title_contains": "Review", "task_identifiers": ["visible-review"]},
    })
    assert response.status_code == 200, response.get_json()
    assert [row["id"] for row in response.get_json()["results"]] == [visible.id]

    response = client.post(path, headers=headers, json={"filters": {
        "state": "completed", "completed_from": "2026-12-16T06:00:00-06:00",
        "completed_to": "2026-12-16T13:00:00Z", "completed_by_user_id": user.id,
    }})
    assert response.status_code == 200
    assert [row["id"] for row in response.get_json()["results"]] == [finished.id]


def test_v2_search_and_count_use_subprocess_bpmn_task_id(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    user, token = _login_user(
        client, db_session, username="subprocess-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    xml = """<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
        targetNamespace="http://m8flow.example/bpmn">
      <bpmn:process id="approval" isExecutable="true">
        <bpmn:startEvent id="start"/>
        <bpmn:subProcess id="review_subprocess">
          <bpmn:startEvent id="sub_start"/>
          <bpmn:userTask id="review_invoice" name="Review invoice"/>
          <bpmn:endEvent id="sub_end"/>
          <bpmn:sequenceFlow id="sub_flow1" sourceRef="sub_start" targetRef="review_invoice"/>
          <bpmn:sequenceFlow id="sub_flow2" sourceRef="review_invoice" targetRef="sub_end"/>
        </bpmn:subProcess>
        <bpmn:endEvent id="end"/>
        <bpmn:sequenceFlow id="flow1" sourceRef="start" targetRef="review_subprocess"/>
        <bpmn:sequenceFlow id="flow2" sourceRef="review_subprocess" targetRef="end"/>
      </bpmn:process>
    </bpmn:definitions>"""
    _, task = _start_real_instance(db_session, tenant_id="t1", user=user, xml=xml)
    definition = task.task_model.task_definition
    assert definition.bpmn_identifier != "review_invoice"
    assert definition.properties_json["__m8f_task_identifier"] == "review_invoice"
    db_session.commit()

    headers = {"Authorization": f"Bearer {token}"}
    search_path = "/v2.0/m8flow/task-review/search"
    response = client.post(search_path, headers=headers, json={"include_filter_options": True})
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    row, = body["results"]
    assert row["id"] == task.id
    assert row["task_name"] == "review_invoice"
    assert row["process_model_identifier"] == "invoices/approval"
    assert body["filter_options"]["tasks"] == [{
        "id": row["task_name"], "label": "Review invoice", "process_model": row["process_model_identifier"],
    }]

    filters = {
        "task_identifiers": [row["task_name"]],
        "process_model_identifiers": [row["process_model_identifier"]],
    }
    response = client.post(search_path, headers=headers, json={"filters": filters})
    assert response.status_code == 200, response.get_json()
    assert [result["id"] for result in response.get_json()["results"]] == [task.id]
    response = client.post(
        "/v2.0/m8flow/task-review/count", headers=headers,
        json={"queries": [{"id": "subprocess", "filters": filters}]},
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["counts"] == [{"id": "subprocess", "count": 1}]


@pytest.mark.parametrize("value", ["invalid-date", "2026-12-16T12:00:00", "0001-01-01T00:00:00+01:00"])
def test_v2_search_returns_a_field_error_for_invalid_dates(client, db_session, value):
    _, token = _login_user(
        client, db_session, username="search-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    response = client.post(
        "/v2.0/m8flow/task-review/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"filters": {"created_from": value}},
    )
    assert response.status_code == 400
    error = response.get_json()
    assert error["error_code"] == "invalid_task_search"
    assert error["errors"] == {"filters.created_from": "Expected an ISO-8601 timestamp with an offset"}


def test_v2_search_reuses_inbox_permission_and_requires_explicit_admin_tenant(client, db_session):
    _, editor_token = _login_user(
        client, db_session, username="search-editor", groups=["t1:editor"], tenant_id="t1"
    )
    path = "/v2.0/m8flow/task-review/search"
    assert client.post(path, headers={"Authorization": f"Bearer {editor_token}"}, json={}).status_code == 403
    _, admin_token = _login_user(
        client, db_session, username="search-admin", groups=["super-admin"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.post(path, headers=headers, json={}).get_json()["error_code"] == "tenant_required"
    assert client.post(path, headers=headers, json={"tenantId": "t1"}).status_code == 200
    assert client.post(path.replace("v2.0", "v1.0"), headers=headers, json={}).status_code == 404


def test_v2_search_requires_selected_tenant_and_reports_unavailable_projection(client, db_session, monkeypatch):
    user, token = _login_user(
        client, db_session, username="search-switching-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    user2, _ = _login_user(
        client, db_session, username="search-switching-reviewer", groups=["t2:reviewer"], tenant_id="t2"
    )
    assert user.id == user2.id
    for tenant in ("t1", "t2"):
        instance = _seed_instance(db_session, tenant_id=tenant, initiator_id=user.id)
        _seed_pending_task(
            db_session, tenant_id=tenant, process_instance_id=instance.id, assignee_user_id=user.id,
            task_name=f"{tenant}-review",
        )
    db_session.commit()
    monkeypatch.delenv("M8FLOW_TASK_VARIABLE_SEARCH_TENANTS", raising=False)
    headers = {"Authorization": f"Bearer {token}"}
    path = "/v2.0/m8flow/task-review/search"
    for tenant in ("t1", "t2"):
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant)
        result = client.post(path, headers=headers, json={"tenantId": "t1"})
        assert result.status_code == 200, result.get_json()
        assert [row["task_name"] for row in result.get_json()["results"]] == [f"{tenant}-review"]
    result = client.post(path, headers=headers, json={"columns": [{"scope": "task", "name": "amount"}]})
    assert result.status_code == 503
    assert result.get_json()["error_code"] == "task_variable_search_unavailable"
    ensure_tenant(db_session, tenant_id="t3", slug="t3")
    instance = _seed_instance(db_session, tenant_id="t3", initiator_id=user.id)
    _seed_pending_task(db_session, tenant_id="t3", process_instance_id=instance.id, assignee_user_id=user.id)
    db_session.commit()
    active_token = encode_auth_token(user=user, extra={"m8flow_tenant_id": "t1"})
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t3")
    stale = client.post(path, headers={"Authorization": f"Bearer {active_token}"}, json={})
    assert stale.status_code == 400
    assert stale.get_json()["error_code"] == "tenant_override_forbidden"
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    assert client.post(path, headers=headers, json={"tenantId": "t1"}).status_code == 400


def test_v2_search_projects_scoped_variables_and_hides_private_fields(client, db_session, monkeypatch):
    from m8flow_core import api

    from m8flow_core.models.task_search_variable import TaskSearchVariableModel

    search = api.task_variable_search
    user, token = _login_user(
        client, db_session, username="variable-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    other, _ = _login_user(
        client, db_session, username="variable-other", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    visible = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id,
        assignee_user_id=user.id, task_name="visible",
    )
    private = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id,
        assignee_user_id=other.id, task_name="private",
    )
    definition = instance.bpmn_process_definition
    definition.properties_json = {
        search.FIELDS: [
            dict(scope="process", process_id="Process_1", task_id="", name="amount", source="amount", type="number"),
            dict(scope="task", process_id="", task_id=visible.task_name, name="amount", source="amount", type="number"),
            dict(scope="task", process_id="", task_id=private.task_name, name="private_note", source="note", type="string"),
        ],
    }
    for scope, guid, number in (("process", "", 6500), ("task", visible.task_guid, 100)):
        db_session.add(TaskSearchVariableModel(
            m8f_tenant_id="t1", process_instance_id=instance.id, process_model_identifier=instance.process_model_identifier,
            configuration_version=search.BPMN_VERSION, scope=scope, name="amount", task_guid=guid, snapshot=False,
            field_key="test", number_value=number,
        ))
    db_session.commit()
    monkeypatch.setenv("M8FLOW_TASK_VARIABLE_SEARCH_TENANTS", "t1")

    path = "/v2.0/m8flow/task-review/search"
    headers = {"Authorization": f"Bearer {token}"}
    predicate = {"scope": "process", "name": "amount", "type": "number", "operator": "gteq", "value": 6500}
    response = client.post(path, headers=headers, json={
        "variables": [predicate],
        "columns": [{"scope": "process", "name": "amount"}, {"scope": "task", "name": "amount"}],
        "sort": {"by": "variable", "scope": "process", "name": "amount", "type": "number"},
        "include_filter_options": True,
    })
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert result["pagination"]["total"] == 1
    assert result["results"][0]["id"] == visible.id
    assert result["results"][0]["variables"] == {"process": {"amount": 6500}, "task": {"amount": 100}}
    assert {option["name"] for option in result["filter_options"]["variables"]} == {"amount"}

    response = client.post(path, headers=headers, json={"variables": [{**predicate, "value": "6500"}]})
    assert response.status_code == 400
    assert "variables.0" in response.get_json()["errors"]
    response = client.post(path, headers=headers, json={"columns": [{"scope": "task", "name": "private_note"}]})
    assert response.status_code == 400
    assert "columns.0" in response.get_json()["errors"]


def test_v2_count_matches_search_totals_per_query_in_request_order(client, db_session, monkeypatch):
    user, token = _login_user(
        client, db_session, username="count-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    other, _ = _login_user(
        client, db_session, username="count-other", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=user.id)
    mine = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="mine",
    )
    _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="unclaimed",
    )
    done = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
        task_name="done",
    )
    _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=other.id,
        task_name="private",
    )
    mine.actual_owner_id = user.id
    done.completed = True
    done.task_status = "COMPLETED"
    db_session.commit()
    monkeypatch.delenv("M8FLOW_TASK_VARIABLE_SEARCH_TENANTS", raising=False)

    headers = {"Authorization": f"Bearer {token}"}
    queries = [
        {"id": "open", "filters": {"state": "open"}},
        {"id": "mine", "filters": {"assignee": "me"}},
        {"id": "unassigned", "filters": {"assignee": "unassigned"}},
        {"id": "all", "filters": {"state": "all"}},
        {"id": "default"},
        {"id": "other-model", "filters": {"process_model_identifiers": ["other/model"]}},
    ]
    response = client.post("/v2.0/m8flow/task-review/count", headers=headers, json={"queries": queries})
    assert response.status_code == 200, response.get_json()
    counts = response.get_json()["counts"]
    assert counts == [
        {"id": "open", "count": 2}, {"id": "mine", "count": 1}, {"id": "unassigned", "count": 1},
        {"id": "all", "count": 3}, {"id": "default", "count": 2}, {"id": "other-model", "count": 0},
    ]
    for query, count in zip(queries, counts):
        search = client.post(
            "/v2.0/m8flow/task-review/search", headers=headers, json={"filters": query.get("filters", {})}
        )
        assert search.get_json()["pagination"]["total"] == count["count"], query

    response = client.post("/v2.0/m8flow/task-review/count", headers=headers, json={"queries": [
        {"id": "ok"}, {"id": "bad", "filters": {"created_from": "2026-12-16"}},
    ]})
    assert response.status_code == 400
    assert response.get_json()["errors"] == {
        "queries.1.filters.created_from": "Expected an ISO-8601 timestamp with an offset"
    }
    predicate = {"scope": "process", "name": "amount", "type": "number", "operator": "gt", "value": 1}
    response = client.post("/v2.0/m8flow/task-review/count", headers=headers, json={
        "queries": [{"id": "standard"}, {"id": "variable", "variables": [predicate]}],
    })
    assert response.status_code == 503
    assert response.get_json()["error_code"] == "task_variable_search_unavailable"
    too_many = {"queries": [{"id": str(i)} for i in range(51)]}
    assert client.post("/v2.0/m8flow/task-review/count", headers=headers, json=too_many).status_code == 400
    assert client.post("/v2.0/m8flow/task-review/count", headers=headers, json={"queries": []}).status_code == 400
    response = client.post("/v2.0/m8flow/task-review/count", headers=headers, json={
        "queries": [{"id": 5}, {"id": "open"}],
    })
    assert response.status_code == 200, response.get_json()
    counts = response.get_json()["counts"]
    assert counts == [{"id": 5, "count": 2}, {"id": "open", "count": 2}]
    assert isinstance(counts[0]["id"], int)
    for bad_id in (5.5, True, ""):
        response = client.post(
            "/v2.0/m8flow/task-review/count", headers=headers, json={"queries": [{"id": bad_id}]}
        )
        assert response.status_code == 400, bad_id


def test_v2_count_reuses_inbox_permission_and_admin_tenant_rules(client, db_session):
    reviewer, _ = _login_user(
        client, db_session, username="count-scope-reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    other, _ = _login_user(
        client, db_session, username="count-scope-other", groups=["t1:reviewer"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=reviewer.id)
    for user in (reviewer, other):
        _seed_pending_task(
            db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=user.id,
            task_name=f"task-{user.id}",
        )
    db_session.commit()
    _, editor_token = _login_user(
        client, db_session, username="count-editor", groups=["t1:editor"], tenant_id="t1"
    )
    path = "/v2.0/m8flow/task-review/count"
    body = {"queries": [{"id": "open"}]}
    assert client.post(path, headers={"Authorization": f"Bearer {editor_token}"}, json=body).status_code == 403
    _, admin_token = _login_user(
        client, db_session, username="count-admin", groups=["super-admin"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.post(path, headers=headers, json=body).get_json()["error_code"] == "tenant_required"
    assert client.post(path, headers=headers, json={**body, "tenantId": "missing"}).status_code == 404
    response = client.post(path, headers=headers, json={**body, "tenantId": "t1"})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["counts"] == [{"id": "open", "count": 2}]
    assert client.post(path.replace("v2.0", "v1.0"), headers=headers, json=body).status_code == 404


def test_v2_search_and_count_respect_owner_only_inbox_access(client, db_session):
    reviewer, _ = _login_user(
        client, db_session, username="search-other-owner", groups=["t1:reviewer"], tenant_id="t1"
    )
    owner, token = _login_user_without_task_grant(
        client, db_session, username="search-assigned-owner", tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=reviewer.id)
    owned = _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=reviewer.id,
    )
    owned.actual_owner_id = owner.id
    _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=owner.id,
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    search = client.post("/v2.0/m8flow/task-review/search", headers=headers, json={})
    assert search.status_code == 200, search.get_json()
    assert [row["id"] for row in search.get_json()["results"]] == [owned.id]
    assert search.get_json()["pagination"]["total"] == 1
    count = client.post(
        "/v2.0/m8flow/task-review/count", headers=headers, json={"queries": [{"id": "open"}]},
    )
    assert count.status_code == 200, count.get_json()
    assert count.get_json()["counts"] == [{"id": "open", "count": 1}]


def test_v2_search_rows_identify_form_owner_and_lane_and_sort_by_assignee(client, db_session):
    from m8flow_core.models.group import GroupModel

    amy, _ = _login_user(client, db_session, username="amy-reviewer", groups=["t1:reviewer"], tenant_id="t1")
    zed, _ = _login_user(client, db_session, username="zed-reviewer", groups=["t1:reviewer"], tenant_id="t1")
    _, admin_token = _login_user(
        client, db_session, username="sort-admin", groups=["super-admin"], tenant_id="t1"
    )
    instance = _seed_instance(db_session, tenant_id="t1", initiator_id=amy.id)
    lane = GroupModel(name="Finance reviewers", identifier="t1:finance-reviewers")
    db_session.add(lane)
    db_session.flush()
    tasks = {}
    for name, owner in (("by-zed", zed), ("unowned", None), ("by-amy", amy)):
        tasks[name] = _seed_pending_task(
            db_session, tenant_id="t1", process_instance_id=instance.id, assignee_user_id=amy.id,
            task_name=name,
        )
        tasks[name].actual_owner_id = owner.id if owner else None
    tasks["by-amy"].lane_assignment_id = lane.id
    db_session.commit()

    response = client.post(
        "/v2.0/m8flow/task-review/search",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"tenantId": "t1", "sort": {"by": "assignee", "dir": "asc"}},
    )
    assert response.status_code == 200, response.get_json()
    rows = response.get_json()["results"]
    assert [row["task_name"] for row in rows] == ["by-amy", "by-zed", "unowned"]
    first = rows[0]
    assert first["assignee"] == "amy-reviewer"
    assert first["lane_group"] == {"id": lane.id, "name": "Finance reviewers"}
    assert first["process_model_identifier"] == "finance/approval"
    assert first["task_guid"] == tasks["by-amy"].task_guid
    assert rows[2]["assignee"] is None and rows[2]["lane_group"] is None


def test_delegated_task_reassign_and_current_membership(client, db_session, monkeypatch):
    from sqlalchemy import delete, select
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel
    from m8flow_core.models.work_item_user import WorkItemUserModel
    from m8flow_backend import identity, workflow

    tenant_id, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    identity.sync_groups(
        db_session, user=users["supervisor"],
        group_identifiers=[f"{tenant_id}:task-reassign"], tenant_id=tenant_id,
    )
    # The original supervisor had an independent override grant. Delegation
    # must work without that grant and must not confer takeover authority.
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel

    override_ids = db_session.scalars(
        select(PermissionAssignmentModel.id)
        .join(PermissionTargetModel)
        .where(PermissionTargetModel.command == "task.override",
               PermissionAssignmentModel.principal_id == users["supervisor"].principal.id)
    ).all()
    db_session.execute(delete(PermissionAssignmentModel).where(PermissionAssignmentModel.id.in_(override_ids)))
    db_session.commit()
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    to_ravi = {"group": "/Finance", "username": "ravi", "subject": "ravi"}
    to_audit = {"group": "/Audit", "username": "auditor", "subject": "auditor"}
    assert client.post(f"{task_url}/claim", headers=headers["asha"], json={}).status_code == 200
    assert _can(client, headers["supervisor"], "POST", f"{task_url}/take-over") is False
    # Delegated reassign does not confer return-to-queue either.
    assert _can(client, headers["supervisor"], "POST", f"{task_url}/unclaim") is False
    assert client.post(f"{task_url}/unclaim", headers=headers["supervisor"], json={}).status_code == 403
    assert _can(client, headers["supervisor"], "POST", f"{task_url}/reassign") is True
    assert client.post(f"{task_url}/reassign", headers=headers["supervisor"], json=to_audit).status_code == 403
    assert client.post(f"{task_url}/reassign", headers=headers["supervisor"], json=to_ravi).status_code == 200
    db_session.refresh(item)
    assert item.actual_owner_id == users["ravi"].id

    # Revoke Ravi's group membership while the original candidate row remains.
    db_session.execute(delete(UserGroupAssignmentModel).where(
        UserGroupAssignmentModel.group_id == item.lane_assignment_id,
        UserGroupAssignmentModel.user_id == users["ravi"].id,
    ))
    db_session.commit()
    assert not workflow.is_task_candidate(
        db_session, tenant_id=tenant_id, work_item_id=item.id, user_id=users["ravi"].id,
    )
    assert _can(client, headers["ravi"], "POST", f"{task_url}/submit-claimed") is False
    assert client.post(f"{task_url}/submit-claimed", headers=headers["ravi"], json={}).status_code == 403
    assert workflow.reconcile_task_owners_for_user(
        db_session, tenant_id=tenant_id, user_id=users["ravi"].id, reason=None,
    ) == 1
    db_session.commit()
    db_session.refresh(item)
    assert item.actual_owner_id is None and item.claimed_at is None

    # Group enrollment is live even without an expanded candidate row.
    identity.sync_lane_groups(db_session, user=users["auditor"], tenant_id=tenant_id, lane_group_identifiers=["Finance"])
    db_session.execute(delete(WorkItemUserModel).where(
        WorkItemUserModel.work_item_id == item.id, WorkItemUserModel.user_id == users["auditor"].id,
    ))
    assert workflow.is_task_candidate(
        db_session, tenant_id=tenant_id, work_item_id=item.id, user_id=users["auditor"].id,
    )


def test_tenant_admin_can_assign_no_lane_task_to_member_without_group(client, db_session, monkeypatch):
    tenant_id, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    item.lane_assignment_id = None
    db_session.commit()
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    choices = client.get(f"{task_url}/assignees", headers=headers["tenant_admin"])
    assert choices.status_code == 200
    assert choices.get_json()["group"] == "__tenant_members__"
    assert "other_admin" in [entry["username"] for entry in choices.get_json()["users"]]
    result = client.post(f"{task_url}/reassign", headers=headers["tenant_admin"], json={
        "group": "__tenant_members__", "username": "other_admin", "subject": "other_admin",
    })
    assert result.status_code == 200, result.get_json()
    db_session.refresh(item)
    assert item.actual_owner_id == users["other_admin"].id
    assert item.owner_assigned_outside_lane


def test_reassign_role_without_lane_membership_cannot_manage_task(client, db_session, monkeypatch):
    tenant_id, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    from m8flow_backend.identity import sync_groups

    sync_groups(db_session, user=users["auditor"], tenant_id=tenant_id,
                group_identifiers=[f"{tenant_id}:task-reassign"])
    db_session.commit()
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    assert _can(client, headers["auditor"], "POST", f"{task_url}/reassign") is False
    assert client.post(f"{task_url}/reassign", headers=headers["auditor"], json={
        "group": "/Finance", "username": "ravi", "subject": "ravi",
    }).status_code == 403
    team = client.get("/v1.0/m8flow/task-review?assignment=team", headers=headers["auditor"])
    assert team.status_code == 200
    assert team.get_json()["results"] == []
    assert team.get_json()["pagination"]["total"] == 0


@pytest.mark.parametrize("removed", (False, True))
def test_scheduler_releases_disabled_or_removed_owner_without_a_request(client, db_session, monkeypatch, removed):
    from types import SimpleNamespace

    from m8flow_backend import scheduler
    from m8flow_backend.integrations.auth.base.errors import UserNotFound
    from m8flow_backend.integrations.auth.base.models import User

    tenant_id, users, headers, item = _seed_finance_queue(client, db_session, monkeypatch)
    task_url = f"/v1.0/m8flow/task-review/{item.id}"
    assert client.post(f"{task_url}/claim", headers=headers["asha"], json={}).status_code == 200
    def get_member(*, username, tenant_ref):
        if removed:
            raise UserNotFound(username)
        return User(username, username, enabled=False)

    directory = SimpleNamespace(get_member=get_member, list_members=lambda *, tenant_ref, **kwargs: [])
    monkeypatch.setattr(
        "m8flow_backend.integrations.auth.get_auth_provider",
        lambda: SimpleNamespace(directory_admin=directory),
    )
    assert scheduler.reconcile_task_owners(limit=1) == 1
    assert scheduler.reconcile_task_owners(limit=1) == 0
    db_session.expire_all()
    assert item.actual_owner_id is None
    assert item.claimed_at is None
    detail = client.get(task_url, headers=headers["ravi"])
    assert detail.status_code == 200
    release = detail.get_json()["activity"][-1]
    assert release["event_type"] == "task_unclaimed"
    assert release["assignment"]["from_name"] == users["asha"].username
    expected_comment = "Released: user removed from tenant" if removed else "Released: user deactivated"
    assert release["assignment"]["comment"] == expected_comment
