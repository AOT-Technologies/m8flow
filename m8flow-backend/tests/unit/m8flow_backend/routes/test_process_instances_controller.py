# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

import pytest

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, import_yaml, sync_groups
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME


def _login_user(
    client, db_session, *, username: str, groups: list[str], tenant_id: str, v1_role: str = "user"
):
    from m8flow_core.services.authorization import ensure_v1_role

    ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id))
    sync_groups(db_session, user=user, group_identifiers=groups, tenant_id=tenant_id)
    import_yaml(db_session, tenant_id=tenant_id)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name=v1_role, user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def _seed_instance(
    db_session,
    *,
    tenant_id: str,
    initiator_id: int,
    process_model_identifier: str,
    start: int | None,
    status: str = "complete",
    bpmn_process_definition_id: int | None = None,
    last_milestone_bpmn_name: str | None = None,
    updated_at: int | None = None,
):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    now = int(time.time())
    terminal = status in {"complete", "error", "terminated"}
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant_id,
        process_model_identifier=process_model_identifier,
        process_model_display_name=process_model_identifier.split("/")[-1],
        process_initiator_id=initiator_id,
        bpmn_process_definition_id=bpmn_process_definition_id,
        status=status,
        started_at=datetime.fromtimestamp(start, UTC) if start is not None else None,
        ended_at=datetime.fromtimestamp(start + 60, UTC) if start is not None and terminal else None,
        created_at=datetime.fromtimestamp(now, UTC),
        updated_at=datetime.fromtimestamp(updated_at if updated_at is not None else now, UTC),
        last_milestone_bpmn_name=last_milestone_bpmn_name,
    )
    db_session.add(instance)
    db_session.flush()
    return instance


def _seed_definition_with_tasks(
    db_session,
    *,
    tenant_id: str,
    process_instance,
    bpmn_xml: str = "<definitions/>",
    task_states: dict[str, str] | None = None,
):
    """Seeds a BpmnProcessDefinition (source_bpmn_xml) + BpmnProcess +
    TaskDefinition/Task rows for the given instance, wires
    process_instance.bpmn_process_definition_id, and returns the
    definition. `task_states` maps bpmn_identifier -> TaskModel.state.
    """
    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import (
        SOURCE_BPMN_XML_PROPERTY_KEY,
        BpmnProcessDefinitionModel,
    )
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant_id,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="Process_1",
        properties_json={SOURCE_BPMN_XML_PROPERTY_KEY: bpmn_xml},
    )
    db_session.add(definition)
    db_session.flush()

    process_instance.bpmn_process_definition_id = definition.id
    db_session.flush()

    bpmn_process = BpmnProcessModel(
        m8f_tenant_id=tenant_id,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash=uuid.uuid4().hex,
    )
    db_session.add(bpmn_process)
    db_session.flush()

    for bpmn_identifier, state in (task_states or {}).items():
        task_definition = TaskDefinitionModel(
            m8f_tenant_id=tenant_id,
            bpmn_process_definition_id=definition.id,
            bpmn_identifier=bpmn_identifier,
            bpmn_name=None,
            typename="Task",
            properties_json={},
        )
        db_session.add(task_definition)
        db_session.flush()

        task = TaskModel(
            m8f_tenant_id=tenant_id,
            guid=str(uuid.uuid4()),
            bpmn_process_id=bpmn_process.id,
            process_instance_id=process_instance.id,
            task_definition_id=task_definition.id,
            state=state,
            properties_json={},
            json_data_hash=uuid.uuid4().hex,
            python_env_data_hash=uuid.uuid4().hex,
        )
        db_session.add(task)
    db_session.flush()
    return definition


def test_editor_lists_instances_with_pagination(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 60,
        status="complete",
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 30,
        status="running",
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["pagination"] == {"count": 2, "total": 2, "pages": 1}
    assert [row["status"] for row in body["results"]] == ["running", "complete"]  # newest first
    assert body["results"][0]["started_by"] == "editor"


def test_status_and_search_filters(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor2", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
        status="complete",
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="onboarding/new-hire",
        start=now,
        status="error",
    )
    db_session.commit()

    by_status = client.get(
        "/v1.0/m8flow/process-instances?status=error",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert by_status.status_code == 200
    assert [r["process_model_identifier"] for r in by_status.get_json()["results"]] == ["onboarding/new-hire"]

    by_search = client.get(
        "/v1.0/m8flow/process-instances?search=invoice",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert by_search.status_code == 200
    assert [r["process_model_identifier"] for r in by_search.get_json()["results"]] == [
        "finance/invoice-approval"
    ]


def test_home_card_filters_active_and_completed_today(client, db_session):
    """the Home Active / Completed today cards link to these filters."""
    user, token = _login_user(
        client, db_session, username="editor711", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    for identifier, start, status in (
        ("live/running", now, "running"),
        ("live/waiting", now, "waiting"),
        ("halted/suspended", now, "suspended"),
        ("done/today", now, "complete"),
        ("done/old", now - 3 * 86400, "complete"),
    ):
        _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=user.id,
            process_model_identifier=identifier,
            start=start,
            status=status,
        )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    active = client.get("/v1.0/m8flow/process-instances?status=active", headers=headers)
    assert active.status_code == 200
    assert {r["process_model_identifier"] for r in active.get_json()["results"]} == {
        "live/running",
        "live/waiting",
    }

    today = client.get("/v1.0/m8flow/process-instances?status=complete&completed=today", headers=headers)
    assert today.status_code == 200
    assert [r["process_model_identifier"] for r in today.get_json()["results"]] == ["done/today"]

    bad = client.get("/v1.0/m8flow/process-instances?completed=yesterday", headers=headers)
    assert bad.status_code == 400


def test_pagination_pages(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor3", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    for i in range(3):
        _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=user.id,
            process_model_identifier="finance/invoice-approval",
            start=now - i,
            status="complete",
        )
    db_session.commit()

    page1 = client.get(
        "/v1.0/m8flow/process-instances?per_page=2&page=1",
        headers={"Authorization": f"Bearer {token}"},
    )
    body1 = page1.get_json()
    assert body1["pagination"] == {"count": 2, "total": 3, "pages": 2}

    page2 = client.get(
        "/v1.0/m8flow/process-instances?per_page=2&page=2",
        headers={"Authorization": f"Bearer {token}"},
    )
    body2 = page2.get_json()
    assert body2["pagination"] == {"count": 1, "total": 3, "pages": 2}


def test_reviewer_gets_empty_page(client, db_session):
    """reviewer lacks the process-instance list grant (and editor
    fallback) in this test's unsynced-YAML fixture setup — [] not 403,
    same convention as list_process_models."""
    user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"results": [], "pagination": {"count": 0, "total": 0, "pages": 0}}


def test_super_admin_lists_all_tenants_without_cookie(client, db_session):
    """No cookie + no tenantId == "All Tenants" for a super-admin: the merged
    cross-tenant list, each row tagged with its owning tenant. `?tenantId=`
    still narrows. Non-super-admins are unaffected (see the isolation tests
    below), because resolve_read_tenant_id delegates them to require_tenant_id.
    """
    user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user.id,
        process_model_identifier="hr/onboarding",
        start=now,
    )
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    merged = client.get(
        "/v1.0/m8flow/process-instances",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert merged.status_code == 200
    rows = merged.get_json()["results"]
    assert {row["tenant_id"] for row in rows} == {"t1", "t2"}

    scoped = client.get(
        "/v1.0/m8flow/process-instances?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped.status_code == 200
    assert {row["tenant_id"] for row in scoped.get_json()["results"]} == {"t1"}


def test_super_admin_opens_any_tenants_instance_detail_without_cookie(client, db_session):
    """Detail + every tab open cross-tenant under All Tenants. Instance ids are
    globally unique, so no tenant is needed to resolve one."""
    user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user.id,
        process_model_identifier="hr/onboarding",
        start=int(time.time()),
    )
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    headers = {"Authorization": f"Bearer {token}"}
    detail = client.get(f"/v1.0/m8flow/process-instances/{instance.id}", headers=headers)
    assert detail.status_code == 200
    assert detail.get_json()["tenant_id"] == "t2"

    for tab in ("events", "milestones", "completable-tasks", "pending-tasks", "completed-tasks"):
        response = client.get(
            f"/v1.0/m8flow/process-instances/{instance.id}/{tab}", headers=headers
        )
        assert response.status_code == 200, tab


def test_super_admin_lifecycle_write_still_requires_concrete_tenant(client, db_session):
    """Reads relax under All Tenants; writes must not. A lifecycle change has
    to land in exactly one tenant."""
    user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user.id,
        process_model_identifier="hr/onboarding",
        start=int(time.time()),
        status="running",
    )
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/terminate",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_required"


def test_tenant_isolation_across_instances(client, db_session):
    """A t2-scoped instance never appears in t1's list."""
    user1, token1 = _login_user(
        client, db_session, username="editor-t1", groups=["t1:editor"], tenant_id="t1"
    )
    user2, _token2 = _login_user(
        client, db_session, username="editor-t2", groups=["t2:editor"], tenant_id="t2"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user1.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=now,
    )
    db_session.commit()

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    response = client.get(
        "/v1.0/m8flow/process-instances",
        headers={"Authorization": f"Bearer {token1}"},
    )
    body = response.get_json()
    assert [r["process_model_identifier"] for r in body["results"]] == ["finance/invoice-approval"]


def test_editor_gets_instance_detail_with_bpmn_xml_and_task_states(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor4", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
        last_milestone_bpmn_name="Invoice Approval",
    )
    _seed_definition_with_tasks(
        db_session,
        tenant_id="t1",
        process_instance=instance,
        bpmn_xml="<definitions>seeded</definitions>",
        task_states={"StartEvent_1": "COMPLETED", "Activity_1": "WAITING"},
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["id"] == instance.id
    assert body["status"] == "waiting"
    assert body["started_by"] == "editor4"
    assert body["updated_at"] == instance.updated_at.isoformat()
    assert body["last_milestone_bpmn_name"] == "Invoice Approval"
    assert "revision" not in body
    assert "bpmn_version_control_identifier" not in body
    assert body["bpmn_xml"] == "<definitions>seeded</definitions>"
    tasks_by_id = {t["bpmn_identifier"]: t["state"] for t in body["tasks"]}
    assert tasks_by_id == {"StartEvent_1": "COMPLETED", "Activity_1": "WAITING"}


def test_called_child_diagram_follows_file_read_on_the_child_model(client, db_session, monkeypatch):
    from m8flow_backend.routes import process_instances_controller as controller

    user, token = _login_user(client, db_session, username="editor-668", groups=["t1:editor"], tenant_id="t1")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/parent",
        start=int(time.time()),
    )
    db_session.commit()
    seen = {}

    def child_detail(session, **kwargs):
        seen["bpmn_process_identifier"] = kwargs["bpmn_process_identifier"]
        return {
            "process_model_identifier": "finance/parent",
            "called_process": {"bpmn_process_identifier": "Child", "process_model_identifier": "finance/child"},
            "bpmn_xml": _DIAGRAM_WITH_LOGIC_XML,
            "tasks": [],
        }

    checked = []
    monkeypatch.setattr(controller.workflow, "get_instance_detail_for_designer", child_detail)
    monkeypatch.setattr(
        controller,
        "user_has_permission",
        lambda _user, method, uri, session=None: checked.append(uri) or uri.endswith("/finance/parent"),
    )

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}?bpmn_process_identifier=Child",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert seen["bpmn_process_identifier"] == "Child"
    # File-read on the parent does not unlock the child's logic.
    assert "/process-model-files/finance/child" in checked
    assert "secret_total" not in response.get_json()["bpmn_xml"]


def test_instance_detail_without_definition_has_null_bpmn_xml_and_no_tasks(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor5", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["bpmn_xml"] is None
    assert body["tasks"] == []
    assert body["last_milestone_bpmn_name"] is None
    assert body["updated_at"] is not None


def test_missing_instance_is_404(client, db_session):
    _user, token = _login_user(
        client, db_session, username="editor6", groups=["t1:editor"], tenant_id="t1"
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances/999999",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


def test_instance_from_another_tenant_is_404_not_leaked(client, db_session):
    """Tenant isolation on the detail route: an instance that exists, just
    not in the caller's tenant, must 404 like it doesn't exist at all."""
    user2, _token2 = _login_user(
        client, db_session, username="editor-other-tenant", groups=["t2:editor"], tenant_id="t2"
    )
    other_instance = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-t1-detail", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{other_instance.id}",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def _seed_other_user(db_session, *, tenant_id: str, username: str):
    """A second initiator (no login/token needed) so owner-filter/owners
    tests can span more than one started_by."""
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(
        db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    )
    db_session.flush()
    return user


def _seed_pending_task(
    db_session,
    *,
    tenant_id: str,
    process_instance_id: int,
    assignee_user_id: int,
    task_title: str | None = "Submit Expense Claim",
    task_name: str = "submit_claim",
    lane_name: str | None = "Submitter",
    completed: bool = False,
    completed_by_user_id: int | None = None,
    updated_at: int | None = None,
):
    import uuid

    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.work_item_user import WorkItemUserModel

    now = int(time.time())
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
        typename="UserTask",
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
        state="COMPLETED" if completed else "READY",
        properties_json={"lane": lane_name} if lane_name else {},
        json_data_hash=uuid.uuid4().hex,
        python_env_data_hash=uuid.uuid4().hex,
    )
    db_session.add(runtime_task)
    db_session.flush()
    task = WorkItemModel(
        m8f_tenant_id=tenant_id,
        process_instance_id=process_instance_id,
        task_guid=runtime_task.guid,
        task_status="COMPLETED" if completed else "READY",
        completed=completed,
        completed_by_user_id=completed_by_user_id,
        created_at=datetime.fromtimestamp(now, UTC),
        updated_at=datetime.fromtimestamp(updated_at if updated_at is not None else now, UTC),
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


def test_started_by_filter(client, db_session):
    user, token = _login_user(
        client, db_session, username="alice", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    bob = _seed_other_user(db_session, tenant_id="t1", username="bob")
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=bob.id,
        process_model_identifier="onboarding/new-hire",
        start=now,
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances?started_by=bob",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["pagination"]["total"] == 1
    assert [r["started_by"] for r in body["results"]] == ["bob"]


def test_timer_started_instances_filter_by_scheduler_label_or_system_username(
    client, db_session
):
    """Both the friendly label and legacy internal username select timer runs."""
    from m8flow_backend.identity import TIMER_SYSTEM_USERNAME, ensure_user

    _, token = _login_user(
        client, db_session, username="timer-list-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    scheduler = ensure_user(
        db_session,
        username=TIMER_SYSTEM_USERNAME,
        service="https://example.test/realms/m8flow",
        service_id=TIMER_SYSTEM_USERNAME,
        email="m8flow-scheduler@example.test",
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=scheduler.id,
        process_model_identifier="timers/recurring",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances?started_by=M8flow%20scheduler",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["pagination"]["total"] == 1
    assert body["results"][0]["id"] == instance.id
    assert body["results"][0]["started_by"] == "M8flow scheduler"

    legacy_filter_response = client.get(
        f"/v1.0/m8flow/process-instances?started_by={TIMER_SYSTEM_USERNAME}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert legacy_filter_response.status_code == 200
    legacy_filter_body = legacy_filter_response.get_json()
    assert legacy_filter_body["pagination"]["total"] == 1
    assert legacy_filter_body["results"][0]["id"] == instance.id

    detail_response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail_response.status_code == 200
    assert detail_response.get_json()["started_by"] == "M8flow scheduler"


def test_sort_oldest_and_recent_start(client, db_session):
    user, token = _login_user(
        client, db_session, username="sorter", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    # Insert out of id/time order so sort actually reorders rows.
    first = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/a",
        start=now - 100,
    )
    second = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/b",
        start=now - 10,
    )
    db_session.commit()

    newest = client.get(
        "/v1.0/m8flow/process-instances",
        headers={"Authorization": f"Bearer {token}"},
    ).get_json()
    assert [r["id"] for r in newest["results"]] == [second.id, first.id]

    oldest = client.get(
        "/v1.0/m8flow/process-instances?sort=oldest",
        headers={"Authorization": f"Bearer {token}"},
    ).get_json()
    assert [r["id"] for r in oldest["results"]] == [first.id, second.id]

    recent_start = client.get(
        "/v1.0/m8flow/process-instances?sort=recent_start",
        headers={"Authorization": f"Bearer {token}"},
    ).get_json()
    assert [r["id"] for r in recent_start["results"]] == [second.id, first.id]

    # Unknown sort falls back to newest, no error.
    fallback = client.get(
        "/v1.0/m8flow/process-instances?sort=bogus",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert fallback.status_code == 200
    assert [r["id"] for r in fallback.get_json()["results"]] == [second.id, first.id]


def test_owners_route_returns_distinct_sorted_usernames(client, db_session):
    user, token = _login_user(
        client, db_session, username="Zoe", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    amir = _seed_other_user(db_session, tenant_id="t1", username="amir")
    now = int(time.time())
    # Zoe initiates two, amir one -> owners is deduped + case-insensitively sorted.
    for i in range(2):
        _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=user.id,
            process_model_identifier="finance/invoice-approval",
            start=now - i,
        )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=amir.id,
        process_model_identifier="onboarding/new-hire",
        start=now,
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances/owners",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {
        "owners": ["amir", "Zoe"],
        "owner_options": [
            {"id": amir.id, "username": "amir"},
            {"id": user.id, "username": "Zoe"},
        ],
    }


def test_owners_route_is_tenant_scoped(client, db_session):
    user1, token1 = _login_user(
        client, db_session, username="owner-t1", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    user2 = _seed_other_user(db_session, tenant_id="t2", username="owner-t2")
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user1.id,
        process_model_identifier="finance/a",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/b",
        start=now,
    )
    db_session.commit()

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    response = client.get(
        "/v1.0/m8flow/process-instances/owners",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {
        "owners": ["owner-t1"],
        "owner_options": [{"id": user1.id, "username": "owner-t1"}],
    }


def test_owners_route_empty_for_denied_caller(client, db_session):
    _user, token = _login_user(
        client, db_session, username="reviewer-owners", groups=["t1:reviewer"], tenant_id="t1"
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances/owners",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"owners": [], "owner_options": []}


def test_editor_lists_instance_events_with_task_definition_columns(client, db_session):
    """Events tab: Task → TaskDefinition labels, not HumanTask.task_title.
    Null actor becomes ``system``. Instance-level events have empty BPMN cells.
    """
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    user, token = _login_user(
        client, db_session, username="editor-events", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    _seed_definition_with_tasks(
        db_session,
        tenant_id="t1",
        process_instance=instance,
        bpmn_xml="<definitions/>",
        task_states={"Event_0jqbb0y": "COMPLETED"},
    )
    task = db_session.query(TaskModel).filter_by(process_instance_id=instance.id).one()
    task_def = db_session.get(TaskDefinitionModel, task.task_definition_id)
    task_def.typename = "StartEvent"
    task_def.bpmn_name = None

    db_session.add(
            WorkItemModel(
                m8f_tenant_id="t1",
                process_instance_id=instance.id,
                task_guid=task.guid,
                task_status="COMPLETED",
                completed=True,
                created_at=datetime.fromtimestamp(1, UTC),
        )
    )
    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            event_type="process_instance_created",
            occurred_at=datetime.fromtimestamp(1756000100.0, UTC),
        )
    )
    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            event_type="task_completed",
            occurred_at=datetime.fromtimestamp(1756000200.5, UTC),
            task_guid=task.guid,
        )
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    rows = response.get_json()["results"]
    assert [r["event_type"] for r in rows] == [
        "process_instance_created",
        "task_completed",
    ]
    created, completed = rows
    assert created["user"] == "system"
    assert created["bpmn_process"] is None
    assert created["task_name"] is None
    assert created["task_identifier"] is None
    assert created["task_type"] is None
    assert completed["user"] == "system"
    assert completed["bpmn_process"] == "Process_1"
    assert completed["task_name"] is None
    assert completed["task_identifier"] == "Event_0jqbb0y"
    assert completed["task_type"] == "StartEvent"
    assert completed["task_name"] != "Submit Expense Claim"
    assert completed["task_guid"] == task.guid
    assert "task_title" not in completed


def test_instance_events_include_every_bpmn_task_type(client, db_session):
    """Core logs only human-task completion and service-task failure, so
    start/script tasks come from task rows (Spiff last_state_change). Spiff
    bookkeeping (BpmnStartTask, BoundaryEventJoin) and unreached (FUTURE)
    tasks stay hidden; the
    real task_failed event is not duplicated and carries the recorded error."""
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-events-all")
    _add_error(db_session, instance=instance, task_guid=tasks["Service_1"].guid, message="proxy said 502")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.get_json()
    rows = body["results"]
    assert [(r["task_identifier"], r["task_type"], r["event_type"]) for r in rows] == [
        ("StartEvent_1", "StartEvent", "task_completed"),
        ("Script_1", "ScriptTask", "task_completed"),
        ("Service_1", "ServiceTask", "task_failed"),
    ]
    start, script, service = rows
    assert start["id"] is None and start["user"] == "system"
    assert start["occurred_at"] == datetime.fromtimestamp(100.25, UTC).isoformat()
    assert script["task_guid"] == tasks["Script_1"].guid
    assert isinstance(service["id"], int)
    assert service["error_message"] == "proxy said 502"
    assert script["error_message"] is None
    assert body["pagination"] == {"count": 3, "total": 3, "pages": 1}
    assert body["filter_options"] == {
        "event_types": ["task_completed", "task_failed"],
        "task_types": ["ScriptTask", "ServiceTask", "StartEvent"],
    }


def test_instance_events_filter_and_paginate(client, db_session):
    token, instance, _tasks = _seed_mixed_task_events(client, db_session, username="editor-events-page")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events?event_type=task_completed&per_page=1&page=2",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert [r["task_identifier"] for r in body["results"]] == ["Script_1"]
    assert body["pagination"] == {"count": 1, "total": 2, "pages": 2}
    # Options describe the unfiltered log so the dropdown never empties itself.
    assert body["filter_options"]["event_types"] == ["task_completed", "task_failed"]

    by_type = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events?task_type=ServiceTask",
        headers={"Authorization": f"Bearer {token}"},
    ).get_json()
    assert [r["task_identifier"] for r in by_type["results"]] == ["Service_1"]


def test_instance_events_missing_instance_is_404(client, db_session):
    _user, token = _login_user(
        client, db_session, username="editor-events-404", groups=["t1:editor"], tenant_id="t1"
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-instances/999999/events",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


def test_instance_events_from_another_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-events-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-events-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{other.id}/events",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_lists_one_current_milestone_not_a_history(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-milestones", groups=["t1:editor"], tenant_id="t1"
    )
    start = 1_783_380_927
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=start,
        status="waiting",
        last_milestone_bpmn_name="Invoice Approval",
    )
    _seed_definition_with_tasks(
        db_session,
        tenant_id="t1",
        process_instance=instance,
        bpmn_xml="<definitions/>",
        task_states={},
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/milestones",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    rows = response.get_json()["results"]
    assert len(rows) == 1
    assert rows[0] == {
        "milestone": "Invoice Approval",
        "bpmn_process": "Process_1",
        "started_at": datetime.fromtimestamp(start, UTC).isoformat(),
    }


def test_milestones_empty_when_last_milestone_unset(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-milestones-empty", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/milestones",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json()["results"] == []


def test_instance_milestones_from_another_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-milestones-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        last_milestone_bpmn_name="Other",
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-milestones-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{other.id}/milestones",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_suspends_and_resumes_instance(client, db_session):
    """Editor uses the default V1 user role — host YAML / allow_uri must
    be enough; do not require the core V1 admin role."""
    user, token = _login_user(
        client, db_session, username="editor-lifecycle", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    suspended = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/suspend",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert suspended.status_code == 200
    assert suspended.get_json() == {"id": instance.id, "status": "suspended"}

    resumed = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/resume",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resumed.status_code == 200
    assert resumed.get_json()["status"] == "running"


def test_editor_terminates_instance(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-terminate", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/terminate",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"id": instance.id, "status": "terminated"}


def test_terminate_complete_instance_is_409(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-terminate-complete", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="complete",
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/terminate",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "invalid_state"


def test_viewer_cannot_suspend_instance(client, db_session):
    user, token = _login_user(
        client, db_session, username="viewer-lifecycle", groups=["t1:viewer"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/suspend",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"


def test_submitter_cannot_suspend_instance_with_process_create_grant(client, db_session):
    """The generic process-instance create grant must not authorize lifecycle writes."""
    user, token = _login_user(
        client, db_session, username="submitter-lifecycle", groups=["t1:submitter"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/suspend",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"


@pytest.mark.parametrize("role", ["viewer", "submitter"])
def test_retry_permission_denial_does_not_reveal_instance_existence(client, db_session, role):
    user, token = _login_user(
        client, db_session, username=f"{role}-retry", groups=[f"t1:{role}"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    existing = client.post(f"/v1.0/m8flow/process-instances/{instance.id}/retry", headers=headers)
    missing = client.post(f"/v1.0/m8flow/process-instances/{instance.id + 1}/retry", headers=headers)

    assert existing.status_code == missing.status_code == 403
    assert existing.get_json() == missing.get_json()
    assert existing.get_json()["error_code"] == "permission_denied"


def test_retry_masks_instances_outside_management_scope(client, db_session):
    editor, token = _login_user(
        client, db_session, username="editor-retry", groups=["t1:editor"], tenant_id="t1"
    )
    other = _seed_other_user(db_session, tenant_id="t1", username="other-initiator")
    outside = _seed_other_user(db_session, tenant_id="t2", username="other-tenant-initiator")
    own, assigned, cross_tenant = [
        _seed_instance(
            db_session,
            tenant_id=tenant_id,
            initiator_id=initiator.id,
            process_model_identifier="finance/invoice-approval",
            start=int(time.time()),
            status="error",
        )
        for tenant_id, initiator in (("t1", editor), ("t1", other), ("t2", outside))
    ]
    _seed_pending_task(db_session, tenant_id="t1", process_instance_id=assigned.id, assignee_user_id=editor.id)
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    def retry(instance_id):
        return client.post(f"/v1.0/m8flow/process-instances/{instance_id}/retry", headers=headers)

    missing = retry(cross_tenant.id + 1)
    assert missing.status_code == 404
    assert missing.get_json()["error_code"] == "not_found"
    for hidden in (assigned, cross_tenant):
        denied = retry(hidden.id)
        assert denied.status_code == 404
        assert denied.get_json() == missing.get_json()

    invalid = retry(own.id)
    assert invalid.status_code == 409
    assert invalid.get_json()["error_code"] == "invalid_state"


@pytest.fixture
def compensation_retry_dispatch(monkeypatch):
    from dataclasses import dataclass
    from unittest.mock import Mock

    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.user import UserModel
    from m8flow_core.services.tenant_users import tenant_identifiers_for, user_belongs_to_tenant

    from m8flow_backend import workflow

    @dataclass
    class RetryCommand:
        tenant_id: str
        process_instance_id: int
        user_id: int
        compensation_only: bool

    def complete(session, command):
        assert command.compensation_only is True
        user = session.get(UserModel, command.user_id)
        assert user_belongs_to_tenant(user, tenant_identifiers_for(session, command.tenant_id))
        instance = session.get(ProcessInstanceModel, command.process_instance_id)
        assert instance.m8f_tenant_id == command.tenant_id
        instance.status = "complete"
        session.flush()
        return instance

    dispatch = Mock(side_effect=complete)
    execute_command = workflow.api.execute_command

    def execute(session, command):
        if isinstance(command, RetryCommand):
            return dispatch(session, command)
        return execute_command(session, command)

    monkeypatch.setattr(workflow.api, "RetryProcessInstanceCommand", RetryCommand)
    monkeypatch.setattr(workflow.api, "execute_command", execute)
    return dispatch


def test_retry_is_scoped_to_the_selected_organization(client, db_session, monkeypatch, compensation_retry_dispatch):
    from types import SimpleNamespace

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from m8flow_backend.integrations.auth.base.models import IssuerRef, TenantRef
    from m8flow_backend.integrations.auth.core.switching import SwitchMode
    from m8flow_backend.integrations.auth.keycloak.claims import verified_claims_from_payload

    editor, _ = _login_user(
        client, db_session, username="multi-org-retry", groups=["t1:editor"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    instances = {
        tenant: _seed_instance(
            db_session, tenant_id=tenant, initiator_id=editor.id,
            process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
        )
        for tenant in ("t1", "t2")
    }
    db_session.commit()

    payload = {
        "sub": editor.service_id,
        "iss": editor.service,
        "preferred_username": editor.username,
        "exp": int(time.time()) + 3600,
        "m8flow_tenant_alias": "t1",
        "organization": {tenant: {"id": tenant, "groups": ["editor"]} for tenant in instances},
    }
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(payload, private_key, algorithm="RS256")

    def verify_token(encoded):
        return verified_claims_from_payload(jwt.decode(encoded, private_key.public_key(), algorithms=["RS256"]))

    provider = SimpleNamespace(
        verify_token=verify_token,
        list_memberships=lambda *, username: verified_claims_from_payload(payload).memberships,
        default_tenant_ref=lambda: TenantRef(alias="m8flow"),
        default_issuer=lambda: IssuerRef(value="m8flow"),
        switch_mode=SwitchMode.COOKIE_ONLY,
    )
    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", lambda: provider)
    # Use the host-scoped cookie set by finalization for both switches.
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    client.set_cookie("access_token", token)
    headers = {"Authorization": f"Bearer {token}"}
    completed = set()

    def retry(tenant):
        return client.post(f"/v1.0/m8flow/process-instances/{instances[tenant].id}/retry", headers=headers)

    for tenant, other in (("t2", "t1"), ("t1", "t2")):
        finalized = client.get("/v1.0/login", query_string={
            "authentication_identifier": "m8flow", "tenant_finalization": "1",
            "tenant": tenant, "redirect_url": "/app",
        })
        assert finalized.status_code == 302, finalized.get_json()
        assert any(
            cookie.startswith(f"{SELECTED_TENANT_COOKIE_NAME}={tenant};")
            for cookie in finalized.headers.getlist("Set-Cookie")
        )

        denied = retry(other)
        assert denied.status_code == 404, denied.get_json()
        assert denied.get_json()["error_code"] == "not_found"
        assert compensation_retry_dispatch.call_count == len(completed)

        retried = retry(tenant)
        assert retried.status_code == 200, retried.get_json()
        assert retried.get_json() == {"id": instances[tenant].id, "status": "complete"}
        assert compensation_retry_dispatch.call_count == len(completed) + 1
        command = compensation_retry_dispatch.call_args.args[1]
        assert (command.tenant_id, command.process_instance_id, command.user_id) == (
            tenant, instances[tenant].id, editor.id,
        )
        completed.add(tenant)
        db_session.expire_all()
        for selected, instance in instances.items():
            assert instance.status == ("complete" if selected in completed else "error")
        assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
        assert client.get("/v1.0/tasks", headers=headers).status_code == 200


def test_super_admin_retry_requires_a_matching_concrete_tenant(client, db_session, compensation_retry_dispatch):
    admin, token = _login_user(
        client, db_session, username="super-admin-retry", groups=["super-admin"], tenant_id="t1"
    )
    outside = _seed_other_user(db_session, tenant_id="t2", username="t2-retry-initiator")
    instances = [
        _seed_instance(
            db_session, tenant_id=tenant, initiator_id=initiator.id,
            process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
        )
        for tenant, initiator in (("t1", admin), ("t2", outside))
    ]
    db_session.commit()
    previous_membership = admin.external_user_id
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    headers = {"Authorization": f"Bearer {token}"}
    path = f"/v1.0/m8flow/process-instances/{instances[1].id}/retry"

    for query, status_code, error_code in (("", 400, "tenant_required"), ("?tenantId=t1", 404, "not_found")):
        denied = client.post(path + query, headers=headers)
        assert (denied.status_code, denied.get_json()["error_code"]) == (status_code, error_code)
        compensation_retry_dispatch.assert_not_called()
        db_session.expire_all()
        assert [instance.status for instance in instances] == ["error", "error"]

    retried = client.post(path + "?tenantId=t2", headers=headers)
    assert retried.status_code == 200, retried.get_json()
    assert retried.get_json() == {"id": instances[1].id, "status": "complete"}
    compensation_retry_dispatch.assert_called_once()
    command = compensation_retry_dispatch.call_args.args[1]
    assert (command.tenant_id, command.process_instance_id) == ("t2", instances[1].id)
    db_session.expire_all()
    assert [instance.status for instance in instances] == ["error", "complete"]
    assert admin.external_user_id == previous_membership


def test_workflow_retry_checks_scope_and_permission_before_compensation(client, db_session, monkeypatch):
    from unittest.mock import Mock

    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    editor, _ = _login_user(client, db_session, username="editor-host-retry", groups=["t1:editor"], tenant_id="t1")
    viewer, _ = _login_user(client, db_session, username="viewer-host-retry", groups=["t1:viewer"], tenant_id="t1")
    outside = _seed_other_user(db_session, tenant_id="t2", username="outside-host-retry")
    own, hidden, cross_tenant = [
        _seed_instance(
            db_session,
            tenant_id=tenant_id,
            initiator_id=initiator.id,
            process_model_identifier="finance/invoice-approval",
            start=int(time.time()),
            status="error",
        )
        for tenant_id, initiator in (("t1", editor), ("t1", viewer), ("t2", outside))
    ]
    editor_id, viewer_id = editor.id, viewer.id
    own_id, hidden_id, cross_tenant_id = own.id, hidden.id, cross_tenant.id
    db_session.commit()
    eligibility = Mock(return_value=False)
    monkeypatch.setattr(workflow, "_has_failed_compensation", eligibility)

    def retry(tenant_id, process_instance_id, user_id):
        return workflow.retry_instance(
            db_session, tenant_id=tenant_id, process_instance_id=process_instance_id, user_id=user_id
        )

    for tenant_id, instance_id in (
        ("t1", cross_tenant_id + 1), ("t1", cross_tenant_id), ("t2", cross_tenant_id), ("t1", hidden_id)
    ):
        with pytest.raises(ApiError) as denied:
            retry(tenant_id, instance_id, editor_id)
        assert denied.value.status_code == 404
        assert denied.value.error_code == "not_found"

    with pytest.raises(ApiError) as forbidden:
        retry("t1", hidden_id, viewer_id)
    assert forbidden.value.status_code == 403
    assert forbidden.value.error_code == "permission_denied"
    eligibility.assert_not_called()

    with pytest.raises(ApiError) as invalid:
        retry("t1", own_id, editor_id)
    assert invalid.value.status_code == 409
    assert invalid.value.error_code == "invalid_state"
    assert "no failed compensation" in invalid.value.message
    eligibility.assert_not_called()


def test_task_retry_availability_and_command_use_the_task_run_target(db_session, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from m8flow_backend import workflow

    tenant_context = Mock(return_value=nullcontext())
    execute_query = Mock(return_value=SimpleNamespace(available=True, attempts=()))
    execute_command = Mock(return_value=SimpleNamespace(id=41, status="waiting"))
    emit = Mock()
    monkeypatch.setattr(workflow, "_acting_tenant_membership", tenant_context)
    monkeypatch.setattr(workflow.api, "execute_query", execute_query)
    monkeypatch.setattr(workflow.api, "execute_command", execute_command)
    monkeypatch.setattr(workflow, "_emit_external_form_requests", emit)

    availability = workflow.task_retry_availability(
        db_session,
        tenant_id="t1",
        process_instance_id=41,
        task_run_id="5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca",
        user_id=7,
    )
    assert availability.available is True
    query = execute_query.call_args.args[1]
    assert isinstance(query, workflow.api.GetTaskRetryAvailabilityQuery)
    assert (query.tenant_id, query.process_instance_id, query.task_run_id, query.user_id) == (
        "t1", 41, "5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca", 7,
    )

    retried = workflow.retry_failed_task_run(
        db_session,
        tenant_id="t1",
        process_instance_id=41,
        task_run_id="5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca",
        user_id=7,
    )
    command = execute_command.call_args.args[1]
    assert isinstance(command, workflow.api.RetryFailedTaskCommand)
    assert (command.tenant_id, command.process_instance_id, command.task_run_id, command.user_id) == (
        "t1", 41, "5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca", 7,
    )
    assert command.commit_attempt is True
    assert retried.id == 41
    emit.assert_called_once_with(db_session, tenant_id="t1", process_instance_id=41)
    assert tenant_context.call_count == 2


@pytest.mark.parametrize(
    ("core_error", "error_code", "status_code"),
    [
        ("RetryInstanceStateError", "invalid_instance_state", 409),
        ("NonRetryableTaskError", "non_retryable_activity", 409),
        ("TaskRetryLimitExceededError", "retry_limit_reached", 409),
        ("UnknownTaskRunError", "not_found", 404),
    ],
)
def test_failed_task_retry_maps_core_rejections_to_api_contract(
    db_session, monkeypatch, core_error, error_code, status_code
):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from m8flow_core import errors

    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    monkeypatch.setattr(
        workflow,
        "_acting_tenant_membership",
        lambda *args, **kwargs: nullcontext(),
    )
    monkeypatch.setattr(
        workflow.api,
        "execute_command",
        Mock(side_effect=getattr(errors, core_error)("retry rejected")),
    )
    with pytest.raises(ApiError) as rejected:
        workflow.retry_failed_task_run(
            db_session,
            tenant_id="t1",
            process_instance_id=41,
            task_run_id="5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca",
            user_id=7,
        )
    assert (rejected.value.error_code, rejected.value.status_code) == (error_code, status_code)


@pytest.mark.parametrize("api_version", ["v1.0", "v2.0"])
def test_task_retry_availability_route_returns_core_attempt_history(client, db_session, monkeypatch, api_version):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    from m8flow_backend import workflow

    editor, token = _login_user(
        client, db_session, username="editor-task-retry-availability", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    db_session.commit()
    started_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    db_session.add(
        TaskRetryAttemptModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            task_run_id="5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca",
            attempt_number=3,
            actor_user_id=editor.id,
            started_at=started_at,
            finished_at=started_at,
            outcome="failed",
            failure_type="ServiceTaskExecutionError",
            failure_message="The service is still unavailable.",
        )
    )
    db_session.commit()
    monkeypatch.setattr(
        workflow,
        "task_retry_availability",
        lambda *args, **kwargs: SimpleNamespace(
            available=False,
            reason=workflow.api.TaskRetryUnavailableReason.retry_limit_reached,
            attempt_limit=3,
            attempts_used=3,
            attempts_remaining=0,
            attempts=(
                workflow.api.TaskRetryAttemptSummary(
                    attempt_number=3,
                    outcome="failed",
                    started_at=started_at,
                    finished_at=started_at,
                    failure_type="ServiceTaskExecutionError",
                ),
            ),
        ),
    )
    task_run_id = "5CB0E5B1-64F6-4219-9E3D-5E1D57EEB6CA"
    response = client.get(
        f"/{api_version}/m8flow/process-instances/{instance.id}/task-runs/{task_run_id}/retry-availability",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.get_json()
    task_run_id = task_run_id.lower()
    assert response.get_json() == {
        "available": False,
        "reason": "retry_limit_reached",
        "attempt_limit": 3,
        "attempts_used": 3,
        "attempts_remaining": 0,
        "attempts": [
            {
                "attempt_number": 3,
                "outcome": "failed",
                "started_at": started_at.isoformat(),
                "finished_at": started_at.isoformat(),
                "failure_type": "ServiceTaskExecutionError",
                "failure_message": "The service is still unavailable.",
                "actor": "editor-task-retry-availability",
            }
        ],
    }


@pytest.mark.parametrize("api_version", ["v1.0", "v2.0"])
def test_failed_task_retry_route_retries_same_instance(client, db_session, monkeypatch, api_version):
    from unittest.mock import Mock

    from m8flow_backend import workflow

    editor, token = _login_user(
        client, db_session, username="editor-task-retry-action", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    db_session.commit()
    retry = Mock(return_value=instance)
    monkeypatch.setattr(workflow, "retry_failed_task_run", retry)
    task_run_id = "5CB0E5B1-64F6-4219-9E3D-5E1D57EEB6CA"
    response = client.post(
        f"/{api_version}/m8flow/process-instances/{instance.id}/task-runs/{task_run_id}/retry",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.get_json()
    task_run_id = task_run_id.lower()
    assert response.get_json() == {"id": instance.id, "status": "error", "task_run_id": task_run_id}
    retry.assert_called_once()
    assert retry.call_args.args[0] is not None
    assert retry.call_args.kwargs == {
        "tenant_id": "t1",
        "process_instance_id": instance.id,
        "task_run_id": task_run_id,
        "user_id": editor.id,
    }


@pytest.mark.parametrize("api_version", ["v1.0", "v2.0"])
@pytest.mark.parametrize("action", ["retry-availability", "retry"])
def test_task_retry_routes_enforce_permission_and_tenant_scope(
    client, db_session, monkeypatch, api_version, action
):
    from unittest.mock import Mock

    from m8flow_backend import workflow

    editor, editor_token = _login_user(
        client, db_session, username=f"editor-task-retry-scope-{api_version}-{action}",
        groups=["t1:editor"], tenant_id="t1",
    )
    _, viewer_token = _login_user(
        client, db_session, username=f"viewer-task-retry-scope-{api_version}-{action}",
        groups=["t1:viewer"], tenant_id="t1",
    )
    outside = _seed_other_user(
        db_session, tenant_id="t2", username=f"outside-task-retry-scope-{api_version}-{action}"
    )
    own = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    cross_tenant = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=outside.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    db_session.commit()

    availability = Mock()
    retry = Mock()
    monkeypatch.setattr(workflow, "task_retry_availability", availability)
    monkeypatch.setattr(workflow, "retry_failed_task_run", retry)
    task_run_id = "5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca"
    path = f"/{api_version}/m8flow/process-instances/{{}}/task-runs/{task_run_id}/{action}"

    forbidden = client.get if action == "retry-availability" else client.post
    denied = forbidden(
        path.format(own.id),
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    hidden = forbidden(
        path.format(cross_tenant.id),
        headers={"Authorization": f"Bearer {editor_token}"},
    )

    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error_code"] == "permission_denied"
    assert hidden.status_code == 404, hidden.get_json()
    assert hidden.get_json()["error_code"] == "not_found"
    availability.assert_not_called()
    retry.assert_not_called()


@pytest.mark.parametrize("api_version", ["v1.0", "v2.0"])
def test_task_retry_permission_check_and_route_require_dedicated_grant(
    client, db_session, api_version
):
    from sqlalchemy import select

    from m8flow_core.models.permission_target import PermissionTargetModel

    editor, token = _login_user(
        client,
        db_session,
        username=f"editor-task-retry-dedicated-{api_version}",
        groups=["t1:editor"],
        tenant_id="t1",
    )
    task_retry_target = db_session.scalars(
        select(PermissionTargetModel).where(
            PermissionTargetModel.command == "task.retry",
            PermissionTargetModel.resource_id == (
                "/process-instances/%/task-runs/%/retry"
            ),
        )
    ).first()
    assert task_retry_target is not None

    # Simulate a tenant that still has the former broad task.retry target after
    # seeding, while keeping its normal process.retry permission materialized.
    # Neither row may satisfy the new dedicated retry capability.
    task_retry_target.resource_id = "/process-instances/%"
    db_session.commit()

    task_run_id = "5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca"
    permission_uri = "/process-instances/{id}/task-runs/{task_run_id}/retry"
    checked = client.post(
        f"/{api_version}/permissions-check",
        json={"requests_to_check": {permission_uri: ["POST"]}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert checked.status_code == 200, checked.get_json()
    assert checked.get_json()["results"][permission_uri]["POST"] is False

    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="error",
    )
    db_session.commit()
    denied = client.post(
        f"/{api_version}/m8flow/process-instances/{instance.id}/task-runs/{task_run_id}/retry",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert denied.status_code == 403, denied.get_json()
    assert denied.get_json()["error_code"] == "permission_denied"


def test_compensation_retry_uses_command_eligibility_instead_of_journal_precheck(client, db_session, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from m8flow_core.errors import InvalidStateError

    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    editor, _ = _login_user(client, db_session, username="editor-retry-command", groups=["t1:editor"], tenant_id="t1")
    instance = _seed_instance(
        db_session, tenant_id="t1", initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
    )

    def retry_command(*, tenant_id, process_instance_id, user_id, compensation_only):
        return SimpleNamespace(
            tenant_id=tenant_id, process_instance_id=process_instance_id, user_id=user_id,
            compensation_only=compensation_only,
        )

    eligibility = Mock(return_value=False)
    execute = Mock(side_effect=[InvalidStateError("Compensation was already retried"), instance])
    monkeypatch.setattr(workflow, "_has_failed_compensation", eligibility)
    monkeypatch.setattr(workflow.api, "RetryProcessInstanceCommand", retry_command)
    monkeypatch.setattr(workflow.api, "execute_command", execute)
    kwargs = {"tenant_id": "t1", "process_instance_id": instance.id, "user_id": editor.id}
    db_session.commit()

    with pytest.raises(ApiError, match="Compensation was already retried") as denied:
        workflow.retry_instance(db_session, **kwargs)
    assert denied.value.status_code == 409
    assert workflow.retry_instance(db_session, **kwargs) is instance
    assert execute.call_count == 2
    assert all(call.args[1] == retry_command(**kwargs, compensation_only=True) for call in execute.call_args_list)
    eligibility.assert_not_called()


def test_compensation_retry_rejects_a_caller_transaction(client, db_session, compensation_retry_dispatch):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.db import get_session_factory

    editor, _ = _login_user(client, db_session, username="editor-retry-boundary", groups=["t1:editor"], tenant_id="t1")
    instance = _seed_instance(
        db_session, tenant_id="t1", initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
    )
    unrelated = _seed_instance(
        db_session, tenant_id="t1", initiator_id=editor.id,
        process_model_identifier="finance/other", start=int(time.time()), status="waiting",
    )
    db_session.commit()
    unrelated.status = "suspended"
    db_session.flush()

    with pytest.raises(RuntimeError, match="requires a session without an active transaction"):
        workflow.retry_instance(db_session, tenant_id="t1", process_instance_id=instance.id, user_id=editor.id)
    compensation_retry_dispatch.assert_not_called()
    assert unrelated.status == "suspended"
    with get_session_factory()() as observer:
        assert observer.get(ProcessInstanceModel, unrelated.id).status == "waiting"
    db_session.rollback()


@pytest.mark.parametrize(
    ("error_code", "status_code"),
    [("invalid_state", 409), ("compensation_failed", 500), ("bpmn_core_error", 500), ("internal_server_error", 500)],
)
def test_retry_http_errors_preserve_only_marked_recovery(
    client, db_session, monkeypatch, compensation_retry_dispatch, error_code, status_code
):
    from unittest.mock import Mock

    from m8flow_core.errors import BpmnCoreError, InvalidStateError
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.user import UserModel

    from m8flow_backend import workflow

    admin, token = _login_user(
        client, db_session, username="super-admin-retry-failure", groups=["super-admin"], tenant_id="t1"
    )
    outside = _seed_other_user(db_session, tenant_id="t2", username="t2-retry-failure-initiator")
    instance = _seed_instance(
        db_session, tenant_id="t2", initiator_id=outside.id,
        process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
    )
    db_session.commit()
    previous_membership = admin.external_user_id

    def execute(session, command):
        assert session.get(UserModel, command.user_id).external_user_id == "t2"
        instance_to_retry = session.get(ProcessInstanceModel, command.process_instance_id)
        instance_to_retry.last_milestone_bpmn_name = "retry checkpoint"
        session.flush()
        if error_code == "invalid_state":
            raise InvalidStateError("Compensation was already retried")
        if error_code == "internal_server_error":
            raise RuntimeError("core exploded")
        error = BpmnCoreError("compensation handler failed")
        if error_code == "compensation_failed":
            error.compensation_recovery_flushed = True
        raise error

    compensation_retry_dispatch.side_effect = execute
    emit = Mock()
    monkeypatch.setattr(workflow, "_emit_external_form_requests", emit)
    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/retry?tenantId=t2",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == status_code, response.get_json()
    assert response.get_json()["error_code"] == error_code
    compensation_retry_dispatch.assert_called_once()
    emit.assert_not_called()
    db_session.expire_all()
    assert instance.last_milestone_bpmn_name == ("retry checkpoint" if error_code == "compensation_failed" else None)
    assert admin.external_user_id == previous_membership


@pytest.mark.parametrize("command_shape", ["missing", "opaque", "positional-only", "incomplete"])
def test_retry_is_unavailable_without_a_compatible_command(client, db_session, monkeypatch, command_shape):
    from m8flow_backend import workflow

    editor, token = _login_user(
        client, db_session, username="editor-legacy-core-retry", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session, tenant_id="t1", initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval", start=int(time.time()), status="error",
    )
    db_session.commit()

    def positional_only(compensation_only, /):
        raise AssertionError("An incompatible command was dispatched")

    def incomplete(*, tenant_id, process_instance_id, compensation_only):
        raise AssertionError("An incompatible command was dispatched")

    if command_shape == "missing":
        monkeypatch.delattr(workflow.api, "RetryProcessInstanceCommand", raising=False)
    else:
        command = {"opaque": dict, "positional-only": positional_only, "incomplete": incomplete}[command_shape]
        monkeypatch.setattr(workflow.api, "RetryProcessInstanceCommand", command)
    monkeypatch.setattr(workflow, "_has_failed_compensation", lambda *_args, **_kwargs: True)
    headers = {"Authorization": f"Bearer {token}"}
    path = f"/v1.0/m8flow/process-instances/{instance.id}"

    detail = client.get(path, headers=headers)
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["has_failed_compensation"] is False
    response = client.post(f"{path}/retry", headers=headers)
    assert response.status_code == 409, response.get_json()
    assert response.get_json()["error_code"] == "invalid_state"


def test_retry_transaction_preserves_checkpoint_after_http_error(client, db_session):
    from pathlib import Path

    from m8flow_core import api

    from m8flow_backend import catalog, workflow

    if not hasattr(api, "validate_compensation_bpmn") or workflow._compensation_only_retry_command() is None:
        pytest.skip("Requires a core wheel with compensation validation and compensation-only retry")
    editor, editor_token = _login_user(
        client, db_session, username="editor-transaction", groups=["t1:editor"], tenant_id="t1"
    )
    _, viewer_token = _login_user(
        client, db_session, username="viewer-transaction", groups=["t1:viewer"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {editor_token}"}
    xml = (Path(__file__).resolve().parents[3] / "fixtures/transaction_cancel.bpmn").read_text(encoding="utf-8")
    catalog._reject_unsupported_constructs(xml)
    definition = workflow.import_definition(
        db_session, tenant_id="t1", user_id=editor.id,
        bpmn_identifier="orders/transaction", source_bpmn_xml=xml,
    )
    db_session.commit()
    instance = api.execute_command(db_session, api.InitializeProcessInstanceFromDefinitionCommand(
        tenant_id="t1", bpmn_process_definition_id=definition.id, process_initiator_id=editor.id,
    ))
    instance_id = instance.id
    db_session.commit()
    detail_uri = f"/v1.0/m8flow/process-instances/{instance_id}"

    def tasks():
        db_session.expire_all()
        return {item.task_title: item.id for item in api.execute_query(db_session, api.GetPendingTasksQuery("t1"))}

    def finish(name):
        work_item_id = tasks()[name]
        claimed = client.put(f"/v1.0/tasks/{work_item_id}/claim", headers=headers)
        assert claimed.status_code == 200, claimed.get_json()
        return client.post(f"/v1.0/tasks/{work_item_id}/complete", headers=headers, json={})

    assert set(tasks()) == {"Cancel order", "Ship order"}
    assert finish("Cancel order").status_code == 200
    assert set(tasks()) == {"Refund charge"}
    # Steps inside the transaction and its compensation handler carry their
    # diagram element ids, so the instance diagram can mark them.
    shown = {(t["bpmn_identifier"], t["state"]) for t in client.get(detail_uri, headers=headers).get_json()["tasks"]}
    assert ("cancel_request", "COMPLETED") in shown
    assert ("undo_charge", "READY") in shown
    failed = finish("Refund charge")
    assert failed.status_code == 500
    assert failed.get_json()["error_code"] == "compensation_failed"
    assert not tasks()
    detail = client.get(detail_uri, headers=headers)
    assert detail.get_json()["has_failed_compensation"] is True
    # The model compensated on its own; nobody cancelled this instance.
    assert detail.get_json()["has_failed_cancel"] is False
    denied = client.post(detail_uri + "/retry", headers={"Authorization": f"Bearer {viewer_token}"})
    assert denied.status_code == 403

    api.execute_command(db_session, api.UpsertProcessInstanceMetadataCommand(
        "t1", instance_id, "operator_fixed", "true", datetime.now(UTC),
    ))
    db_session.commit()
    retried = client.post(detail_uri + "/retry", headers=headers)
    assert retried.status_code == 200, retried.get_json()
    assert set(tasks()) == {"After cancel"}
    journal = api.execute_query(db_session, api.GetProcessInstanceCompensationsQuery("t1", instance_id))
    assert [(record.status, record.attempts) for record in journal] == [("completed", 2), ("completed", 1)]
    assert client.post(detail_uri + "/retry", headers=headers).status_code == 409
    assert set(tasks()) == {"After cancel"}
    assert finish("After cancel").status_code == 200
    assert not tasks()


def test_instance_detail_maps_a_suffixed_compensation_helper_to_its_handler(client, db_session):
    """Core suffixes a compensation helper's generated ids (`..._1`) when one
    already exists in the model; the handler must still map onto the diagram."""
    from pathlib import Path

    from m8flow_core import api
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from sqlalchemy import select

    from m8flow_backend import workflow

    editor, token = _login_user(client, db_session, username="editor-suffix", groups=["t1:editor"], tenant_id="t1")
    headers = {"Authorization": f"Bearer {token}"}
    fixture = Path(__file__).resolve().parents[3] / "fixtures/transaction_cancel.bpmn"
    # Takes the helper's `<helper>_start` id, so core must name it `..._1`.
    xml = fixture.read_text(encoding="utf-8").replace(
        "</process>", '<textAnnotation id="__m8f_compensation_undo_charge_start"/></process>'
    )
    definition = workflow.import_definition(
        db_session, tenant_id="t1", user_id=editor.id, bpmn_identifier="orders/suffixed", source_bpmn_xml=xml,
    )
    db_session.commit()
    instance = api.execute_command(db_session, api.InitializeProcessInstanceFromDefinitionCommand(
        tenant_id="t1", bpmn_process_definition_id=definition.id, process_initiator_id=editor.id,
    ))
    db_session.commit()

    def pending():
        db_session.expire_all()
        return {item.task_title: item.id for item in api.execute_query(db_session, api.GetPendingTasksQuery("t1"))}

    cancel_id = pending()["Cancel order"]
    assert client.put(f"/v1.0/tasks/{cancel_id}/claim", headers=headers).status_code == 200
    assert client.post(f"/v1.0/tasks/{cancel_id}/complete", headers=headers, json={}).status_code == 200
    assert set(pending()) == {"Refund charge"}

    # Core really did suffix the helper (otherwise this test proves nothing).
    stored = set(db_session.scalars(
        select(TaskDefinitionModel.bpmn_identifier)
        .join(TaskModel, TaskModel.task_definition_id == TaskDefinitionModel.id)
        .where(TaskModel.process_instance_id == instance.id)
    ))
    assert "__m8f_compensation_undo_charge_1::undo_charge" in stored

    tasks = client.get(f"/v1.0/m8flow/process-instances/{instance.id}", headers=headers).get_json()["tasks"]
    assert ("undo_charge", "READY") in {(task["bpmn_identifier"], task["state"]) for task in tasks}


def test_lifecycle_other_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-lifecycle-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-lifecycle-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.post(
        f"/v1.0/m8flow/process-instances/{other.id}/terminate",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_lists_only_own_incomplete_candidate_tasks(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-completable", groups=["t1:editor"], tenant_id="t1"
    )
    other = _seed_other_user(db_session, tenant_id="t1", username="other-candidate")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    mine = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
        task_title="Submit Expense Claim",
        task_name="submit_claim",
        lane_name="Submitter",
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=other.id,
        task_title="Manager Review",
        task_name="manager_review",
        lane_name="Manager",
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
        task_title="Already done",
        task_name="done_step",
        completed=True,
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/completable-tasks",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    rows = response.get_json()["results"]
    assert rows[0].pop("waiting_for")["type"] == "user"
    assert rows == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "lane_name": "Submitter",
        }
    ]
    assert "name" not in rows[0]


def test_pending_tasks_show_waiting_for_and_can_complete(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-pending", groups=["t1:editor"], tenant_id="t1"
    )
    other = _seed_other_user(db_session, tenant_id="t1", username="the-approver")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    theirs = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=other.id,
        task_title="Manager Review",
        task_name="manager_review",
        lane_name="Manager",
    )
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/pending-tasks", headers=headers
    )
    assert response.status_code == 200
    rows = response.get_json()["results"]
    assert [row["id"] for row in rows] == [theirs.id]
    assert rows[0]["can_complete"] is False
    assert rows[0]["waiting_for"]["type"] == "user"
    assert rows[0]["waiting_for"]["label"] == "the-approver"
    # Still not offered under Tasks I can complete.
    completable = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/completable-tasks", headers=headers
    )
    assert completable.get_json()["results"] == []


def test_pending_tasks_offer_go_only_to_candidates_who_can_submit(client, db_session):
    """Go opens Task Review, so can_complete also needs its submit grant.
    An editor works their own task; a viewer candidate would be sent to Home."""
    for username, group, expected in (
        ("editor-go", "t1:editor", True),
        ("viewer-go", "t1:viewer", False),
    ):
        user, token = _login_user(
            client, db_session, username=username, groups=[group], tenant_id="t1"
        )
        instance = _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=user.id,
            process_model_identifier="finance/no-lanes",
            start=int(time.time()),
            status="user_input_required",
        )
        task = _seed_pending_task(
            db_session,
            tenant_id="t1",
            process_instance_id=instance.id,
            assignee_user_id=user.id,
            lane_name=None,
        )
        db_session.commit()

        response = client.get(
            f"/v1.0/m8flow/process-instances/{instance.id}/pending-tasks",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        rows = response.get_json()["results"]
        assert [(row["id"], row["can_complete"]) for row in rows] == [(task.id, expected)]


def test_pending_tasks_from_another_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-pending-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()
    _user1, token1 = _login_user(
        client, db_session, username="editor-pending-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    response = client.get(
        f"/v1.0/m8flow/process-instances/{other.id}/pending-tasks",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_completable_tasks_empty_when_instance_is_suspended(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-suspended-completable", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="suspended",
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
        task_title="Submit Expense Claim",
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/completable-tasks",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json()["results"] == []


def test_completable_tasks_empty_when_caller_is_not_a_candidate(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-not-candidate", groups=["t1:editor"], tenant_id="t1"
    )
    other = _seed_other_user(db_session, tenant_id="t1", username="the-candidate")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=other.id,
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/completable-tasks",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json()["results"] == []


def test_completable_tasks_from_another_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-completable-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-completable-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{other.id}/completable-tasks",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_lists_completed_by_me_and_all_completed(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-completed", groups=["t1:editor"], tenant_id="t1"
    )
    other = _seed_other_user(db_session, tenant_id="t1", username="other-completer")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    mine = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
        task_title="Submit Expense Claim",
        task_name="submit_claim",
        completed=True,
        completed_by_user_id=user.id,
        updated_at=1_100,
    )
    theirs = _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=other.id,
        task_title=None,
        task_name="manager_review",
        completed=True,
        completed_by_user_id=other.id,
        updated_at=2_100,
    )
    _seed_pending_task(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        assignee_user_id=user.id,
        task_title="Still open",
        task_name="still_open",
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/completed-tasks",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    payload = response.get_json()
    mine_by = user.display_name or user.username
    other_by = other.display_name or other.username
    assert payload["completed_by_me"] == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "completed_by": mine_by,
            "updated_at": "1970-01-01T00:18:20+00:00",
        }
    ]
    assert payload["all_completed"] == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "completed_by": mine_by,
            "updated_at": "1970-01-01T00:18:20+00:00",
        },
        {
            "id": theirs.id,
            "task_title": None,
            "task_name": "manager_review",
            "completed_by": other_by,
            "updated_at": "1970-01-01T00:35:00+00:00",
        },
    ]
    assert "name" not in payload["all_completed"][0]


def test_completed_tasks_from_another_tenant_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-completed-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    _user1, token1 = _login_user(
        client, db_session, username="editor-completed-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{other.id}/completed-tasks",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def test_editor_deletes_finished_instance(client, db_session):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    user, token = _login_user(
        client, db_session, username="editor-delete", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="complete",
    )
    db_session.commit()
    instance_id = instance.id

    response = client.delete(
        f"/v1.0/m8flow/process-instances/{instance_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"id": instance_id, "deleted": True}
    db_session.expire_all()
    assert db_session.get(ProcessInstanceModel, instance_id) is None

    again = client.delete(
        f"/v1.0/m8flow/process-instances/{instance_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert again.status_code == 404


def test_delete_active_instance_is_409(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-delete-active", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.delete(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_instance_not_finished"


def test_viewer_cannot_delete_instance(client, db_session):
    user, token = _login_user(
        client, db_session, username="viewer-delete", groups=["t1:viewer"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="complete",
    )
    db_session.commit()

    response = client.delete(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


def test_delete_other_tenant_instance_is_404(client, db_session):
    user2, _token2 = _login_user(
        client, db_session, username="editor-delete-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=user2.id,
        process_model_identifier="finance/other",
        start=int(time.time()),
        status="complete",
    )
    db_session.commit()
    _user1, token1 = _login_user(
        client, db_session, username="editor-delete-t1", groups=["t1:editor"], tenant_id="t1"
    )
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")

    response = client.delete(
        f"/v1.0/m8flow/process-instances/{other.id}",
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert response.status_code == 404


def _seed_mixed_task_events(client, db_session, *, username: str, status: str = "error"):
    """An instance whose task rows cover the Events-tab cases: real BPMN tasks
    (start / script / service), Spiff bookkeeping tasks (BpmnStartTask, a
    boundary-event join), and a not-yet-reached task. Service_1 also has
    core's real ``task_failed`` event. Returns (token, instance,
    tasks_by_bpmn_identifier)."""
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    user, token = _login_user(client, db_session, username=username, groups=["t1:editor"], tenant_id="t1")
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/all-events",
        start=int(time.time()),
        status=status,
    )
    _seed_definition_with_tasks(
        db_session,
        tenant_id="t1",
        process_instance=instance,
        task_states={
            "Root_Start": "COMPLETED",
            "StartEvent_1": "COMPLETED",
            "Script_1": "COMPLETED",
            "Script_1.BoundaryEventJoin": "COMPLETED",
            "Service_1": "ERROR",
            "Later_1": "FUTURE",
        },
    )
    typenames = {
        "Root_Start": "BpmnStartTask",
        "StartEvent_1": "StartEvent",
        "Script_1": "ScriptTask",
        "Script_1.BoundaryEventJoin": "BoundaryEventJoin",
        "Service_1": "ServiceTask",
        "Later_1": "UserTask",
    }
    stamps = {
        "Root_Start": 100.0,
        "StartEvent_1": 100.25,
        "Script_1": 101.5,
        "Script_1.BoundaryEventJoin": 101.75,
        "Service_1": 102.75,
        "Later_1": 99.0,
    }
    tasks = {}
    for task, task_def in (
        db_session.query(TaskModel, TaskDefinitionModel)
        .join(TaskDefinitionModel, TaskDefinitionModel.id == TaskModel.task_definition_id)
        .filter(TaskModel.process_instance_id == instance.id)
    ):
        task_def.typename = typenames[task_def.bpmn_identifier]
        task.properties_json = {"last_state_change": stamps[task_def.bpmn_identifier]}
        tasks[task_def.bpmn_identifier] = task
    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            event_type="task_failed",
            occurred_at=datetime.fromtimestamp(102.0, UTC),
            task_guid=tasks["Service_1"].guid,
        )
    )
    db_session.commit()
    return token, instance, tasks


def _add_error(db_session, *, instance, task_guid, message):
    from m8flow_backend.models.process_instance_error import ProcessInstanceErrorModel

    db_session.add(
        ProcessInstanceErrorModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            task_guid=task_guid,
            message=message,
            created_at_in_seconds=int(time.time()),
        )
    )
    db_session.commit()


def test_instance_detail_tasks_carry_guid_type_and_state_change(client, db_session):
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-detail-tasks")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    by_id = {t["bpmn_identifier"]: t for t in response.get_json()["tasks"]}
    assert by_id["Script_1"] == {
        "guid": tasks["Script_1"].guid,
        "task_run_id": tasks["Script_1"].guid,
        "bpmn_identifier": "Script_1",
        "bpmn_name": None,
        "typename": "ScriptTask",
        "state": "COMPLETED",
        "last_state_change": 101.5,
        "called_process_identifier": None,
    }


def test_instance_detail_shows_latest_manual_task_retry_failure(client, db_session):
    from datetime import datetime, timezone

    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    token, instance, tasks = _seed_mixed_task_events(
        client, db_session, username="editor-detail-task-retry-error"
    )
    db_session.add(
        TaskRetryAttemptModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            task_run_id=tasks["Service_1"].guid,
            attempt_number=1,
            actor_user_id=instance.process_initiator_id,
            started_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            finished_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            outcome="failed",
            failure_type="ServiceTaskExecutionError",
            failure_message="The service is still unavailable.",
        )
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["error_message"] == "The service is still unavailable."


def test_events_include_task_retry_history_after_instance_completes(client, db_session):
    from datetime import datetime, timedelta, timezone

    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    username = "editor-completed-task-retry-history"
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username=username)
    instance.status = "complete"
    started_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.add_all(
        [
            TaskRetryAttemptModel(
                m8f_tenant_id="t1",
                process_instance_id=instance.id,
                task_run_id=tasks["Script_1"].guid,
                attempt_number=1,
                actor_user_id=instance.process_initiator_id,
                started_at=started_at,
                finished_at=started_at + timedelta(seconds=2),
                outcome="succeeded",
            ),
            TaskRetryAttemptModel(
                m8f_tenant_id="t1",
                process_instance_id=instance.id,
                task_run_id=tasks["Script_1"].guid,
                attempt_number=2,
                actor_user_id=instance.process_initiator_id,
                started_at=started_at + timedelta(minutes=1),
                finished_at=started_at + timedelta(minutes=1, seconds=2),
                outcome="failed",
                failure_type="WorkflowTaskException",
                failure_message="The script still cannot process this record.",
            ),
        ]
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.get_json()
    retry_events = [
        event
        for event in response.get_json()["results"]
        if event.get("retry_attempt_number") is not None
    ]
    assert [event["retry_attempt_number"] for event in retry_events] == [1, 2]
    assert [event["retry_outcome"] for event in retry_events] == ["succeeded", "failed"]
    assert [event["event_type"] for event in retry_events] == [
        "task_retry_succeeded",
        "task_retry_failed",
    ]
    assert all(event["user"] == username for event in retry_events)
    assert retry_events[0]["error_message"] is None
    assert retry_events[1]["error_message"] == "The script still cannot process this record."


@pytest.mark.parametrize(
    (
        "attempt_outcome",
        "retried_task_key",
        "failed_task_key",
        "failure_message",
        "expected_message",
    ),
    [
        (
            "failed",
            "Script_1",
            "Script_1",
            "ScriptTask: retry still raises",
            "ScriptTask: retry still raises",
        ),
        (
            "succeeded",
            "Service_1",
            "Script_1",
            None,
            "ScriptTask 'Script_1' failed after the retried task completed.",
        ),
    ],
    ids=["retried-script-fails", "later-script-fails-after-retry"],
)
def test_task_retry_persists_script_failure_for_detail_and_events(
    client,
    db_session,
    monkeypatch,
    attempt_outcome,
    retried_task_key,
    failed_task_key,
    failure_message,
    expected_message,
):
    """Retry errors must not depend on the detail-only retry-ledger fallback."""
    from contextlib import nullcontext
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    from m8flow_backend import workflow

    token, instance, tasks = _seed_mixed_task_events(
        client,
        db_session,
        username=f"editor-script-retry-error-{attempt_outcome}-{retried_task_key}",
    )
    started_at = datetime.now(timezone.utc) - timedelta(seconds=2)

    def execute_retry(session, command):
        assert isinstance(command, workflow.api.RetryFailedTaskCommand)
        session.add(
            TaskRetryAttemptModel(
                m8f_tenant_id="t1",
                process_instance_id=instance.id,
                task_run_id=tasks[retried_task_key].guid,
                attempt_number=1,
                actor_user_id=instance.process_initiator_id,
                started_at=started_at,
                finished_at=started_at + timedelta(seconds=1),
                outcome=attempt_outcome,
                failure_type="WorkflowTaskException" if failure_message else None,
                failure_message=failure_message,
            )
        )
        session.add_all(
            [
                ProcessInstanceEventModel(
                    m8f_tenant_id="t1",
                    process_instance_id=instance.id,
                    event_type="process_instance_retried",
                    occurred_at=started_at,
                    user_id=instance.process_initiator_id,
                ),
                ProcessInstanceEventModel(
                    m8f_tenant_id="t1",
                    process_instance_id=instance.id,
                    event_type="task_failed",
                    occurred_at=started_at + timedelta(milliseconds=500),
                    task_guid=tasks[failed_task_key].guid,
                ),
                ProcessInstanceEventModel(
                    m8f_tenant_id="t1",
                    process_instance_id=instance.id,
                    event_type="process_instance_error",
                    occurred_at=started_at + timedelta(seconds=1),
                    user_id=instance.process_initiator_id,
                ),
            ]
        )
        session.flush()
        return instance

    monkeypatch.setattr(workflow, "_acting_tenant_membership", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(workflow.api, "execute_command", execute_retry)
    monkeypatch.setattr(workflow, "_emit_external_form_requests", Mock())

    workflow.retry_failed_task_run(
        db_session,
        tenant_id="t1",
        process_instance_id=instance.id,
        task_run_id=tasks[retried_task_key].guid,
        user_id=instance.process_initiator_id,
    )
    db_session.commit()

    detail = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["error_message"] == expected_message

    events = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert events.status_code == 200, events.get_json()
    failure = next(
        event
        for event in events.get_json()["results"]
        if event["event_type"] == "task_failed"
        and event["task_guid"] == tasks[failed_task_key].guid
        and event["error_message"] == expected_message
    )
    assert failure["error_message"] == expected_message


def test_instance_detail_keeps_retried_completed_task_out_of_failed_task_list(client, db_session):
    """A historical failure remains in event history but does not override the
    task's current completed state after a successful retry."""
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    token, instance, tasks = _seed_mixed_task_events(
        client, db_session, username="editor-detail-task-retry-then-failure"
    )
    retried_task = tasks["Script_1"]
    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="t1",
            process_instance_id=instance.id,
            event_type="task_failed",
            occurred_at=datetime.fromtimestamp(101.0, UTC),
            task_guid=retried_task.guid,
        )
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.get_json()
    task_states = {
        task["bpmn_identifier"]: task["state"] for task in response.get_json()["tasks"]
    }
    assert task_states["Script_1"] == "COMPLETED"
    assert task_states["Service_1"] == "ERROR"
    assert [identifier for identifier, state in task_states.items() if state == "ERROR"] == [
        "Service_1"
    ]


def test_instance_detail_to_task_guid_keeps_only_tasks_finished_by_then(client, db_session):
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-time-travel")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}?to_task_guid={tasks['Script_1'].guid}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert {t["bpmn_identifier"] for t in response.get_json()["tasks"]} == {
        "Root_Start",
        "StartEvent_1",
        "Script_1",
    }


def test_instance_detail_to_task_guid_rejects_unfinished_or_foreign_task(client, db_session):
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-time-travel-bad")
    headers = {"Authorization": f"Bearer {token}"}

    future = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}?to_task_guid={tasks['Later_1'].guid}", headers=headers
    )
    unknown = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}?to_task_guid=not-a-task", headers=headers
    )

    assert future.status_code == 400
    assert unknown.status_code == 404


def test_instance_detail_error_message_only_for_errored_instance(client, db_session):
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-error-banner")
    _add_error(db_session, instance=instance, task_guid=tasks["Service_1"].guid, message="proxy said 502")
    headers = {"Authorization": f"Bearer {token}"}

    errored = client.get(f"/v1.0/m8flow/process-instances/{instance.id}", headers=headers).get_json()
    assert errored["error_message"] == "proxy said 502"

    instance.status = "running"
    db_session.commit()
    running = client.get(f"/v1.0/m8flow/process-instances/{instance.id}", headers=headers).get_json()
    assert running["error_message"] is None


def test_editor_reads_one_task_with_its_data(client, db_session):
    from m8flow_core.models.json_data import JsonDataModel

    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-task-data")
    script = tasks["Script_1"]
    script.json_data_hash = JsonDataModel.create_or_update_from_payload(db_session, "t1", {"invoice_total": 1250})
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/tasks/{script.guid}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "guid": script.guid,
        "bpmn_identifier": "Script_1",
        "bpmn_name": None,
        "typename": "ScriptTask",
        "state": "COMPLETED",
        "last_state_change": 101.5,
        "data": {"invoice_total": 1250},
    }


def test_task_data_is_its_own_not_the_instances_later_variables(client, db_session):
    """Core's task rows keep {}; a task's own data is rebuilt from the deltas in
    the saved workflow state. The instance's variables -- which include what later
    steps collected -- are never shown in its place."""
    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.json_data import JsonDataModel

    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-task-state-data")
    root, script = tasks["Root_Start"].guid, tasks["Script_1"].guid
    state = {
        "tasks": {
            root: {"parent": None, "data": {}, "delta": {}},
            script: {"parent": root, "data": {}, "delta": {"updates": {"invoice_total": 1250}, "deletions": []}},
        }
    }
    bpmn_process = db_session.get(BpmnProcessModel, tasks["Script_1"].bpmn_process_id)
    bpmn_process.json_data_hash = JsonDataModel.create_or_update_from_payload(
        db_session,
        "t1",
        {"invoice_total": 1250, "ssn": "123-45-6789", "__m8f_workflow_state_json": json.dumps(state)},
    )
    instance.bpmn_process_id = bpmn_process.id
    db_session.commit()

    def data_of(task_name):
        response = client.get(
            f"/v1.0/m8flow/process-instances/{instance.id}/tasks/{tasks[task_name].guid}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        return response.get_json()["data"]

    assert data_of("Script_1") == {"invoice_total": 1250}
    assert data_of("Service_1") == {}  # absent from the saved state


def test_task_of_another_instance_is_404(client, db_session):
    token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-task-other")
    _token2, other, other_tasks = _seed_mixed_task_events(client, db_session, username="editor-task-other-2")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/tasks/{other_tasks['Script_1'].guid}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 404


def test_task_from_another_tenant_is_404(client, db_session):
    _token, instance, tasks = _seed_mixed_task_events(client, db_session, username="editor-task-t1")
    _user, token_t2 = _login_user(client, db_session, username="editor-task-t2", groups=["t2:editor"], tenant_id="t2")

    response = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/tasks/{tasks['Script_1'].guid}",
        headers={"Authorization": f"Bearer {token_t2}"},
    )

    assert response.status_code == 404


def test_submitter_reads_task_data_of_own_instances_only(client, db_session):
    """a submitter reads the task data of an instance they started, and
    permissions-check says so for the UI; another user's instance stays 404."""
    from m8flow_core.models.json_data import JsonDataModel

    _editor_token, mine, tasks = _seed_mixed_task_events(client, db_session, username="editor-task-grant")
    _other_token, theirs, their_tasks = _seed_mixed_task_events(client, db_session, username="editor-task-grant-2")
    submitter, submitter_token = _login_user(
        client, db_session, username="submitter-task-grant", groups=["t1:submitter"], tenant_id="t1"
    )
    _admin, admin_token = _login_user(
        client, db_session, username="admin-task-grant", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    mine.process_initiator_id = submitter.id
    tasks["Script_1"].json_data_hash = JsonDataModel.create_or_update_from_payload(
        db_session, "t1", {"invoice_total": 1250}
    )
    db_session.commit()
    task_url = f"/v1.0/m8flow/process-instances/{mine.id}/tasks/{tasks['Script_1'].guid}"
    their_task_url = f"/v1.0/m8flow/process-instances/{theirs.id}/tasks/{their_tasks['Script_1'].guid}"

    def get(url, token):
        return client.get(url, headers={"Authorization": f"Bearer {token}"})

    own = get(task_url, submitter_token)
    assert own.status_code == 200
    assert own.get_json()["data"] == {"invoice_total": 1250}
    assert get(their_task_url, submitter_token).status_code == 404
    assert get(task_url, admin_token).status_code == 200

    checked = client.post(
        "/v1.0/permissions-check",
        json={"requests_to_check": {f"/v1.0/task-data/{mine.id}": ["GET"]}},
        headers={"Authorization": f"Bearer {submitter_token}"},
    )
    assert checked.get_json()["results"][f"/v1.0/task-data/{mine.id}"]["GET"] is True


_DIAGRAM_WITH_LOGIC_XML = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"'
    ' xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core">'
    '<bpmn:process id="p"><!-- comment_secret -->'
    "<spiffworkflow:preScript>pre_secret</spiffworkflow:preScript>"
    '<bpmn:scriptTask id="Task_Calc" name="Calc" spiffworkflow:expression="attr_secret">'
    "<bpmn:extensionElements><spiffworkflow:serviceTaskOperator id=\"http/GetRequest\"/>"
    "</bpmn:extensionElements><bpmn:script>secret_total = 42</bpmn:script></bpmn:scriptTask>"
    '<bpmn:sequenceFlow id="Flow_1" sourceRef="Task_Calc" targetRef="End">'
    "<bpmn:conditionExpression>amount &gt; 1000</bpmn:conditionExpression></bpmn:sequenceFlow>"
    "</bpmn:process></bpmn:definitions>"
)


def test_submitter_reads_only_instances_they_started(client, db_session):
    """a submitter lists and opens only instances they started. Another
    user's instance is 404 on the detail and every tab, and the started-by filter
    has no other users. the submitter's diagram keeps its shapes but not
    the model logic (scripts, expressions, Spiff config). Tenant-admin still reads
    tenant-wide, full diagram included (editor and viewer are own-only)."""
    editor, _editor_token = _login_user(
        client, db_session, username="editor-534", groups=["t1:editor"], tenant_id="t1"
    )
    _admin, admin_token = _login_user(
        client, db_session, username="admin-534", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    submitter, submitter_token = _login_user(
        client, db_session, username="submitter-534", groups=["t1:submitter"], tenant_id="t1"
    )
    now = int(time.time())
    own = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=submitter.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    other = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_definition_with_tasks(
        db_session, tenant_id="t1", process_instance=own, bpmn_xml=_DIAGRAM_WITH_LOGIC_XML
    )
    db_session.commit()

    def get(url, token):
        return client.get(url, headers={"Authorization": f"Bearer {token}"})

    listed = get("/v1.0/m8flow/process-instances", submitter_token).get_json()
    assert [row["id"] for row in listed["results"]] == [own.id]
    assert listed["pagination"]["total"] == 1
    assert get("/v1.0/m8flow/process-instances/owners", submitter_token).get_json() == {
        "owners": [],
        "owner_options": [],
    }
    assert [row["id"] for row in get("/v1.0/m8flow/home-recent-instances", submitter_token).get_json()] == [
        own.id
    ]

    other_url = f"/v1.0/m8flow/process-instances/{other.id}"
    for suffix in ("", "/events", "/milestones", "/completable-tasks", "/pending-tasks", "/completed-tasks"):
        assert get(other_url + suffix, submitter_token).status_code == 404, suffix

    own_detail = get(f"/v1.0/m8flow/process-instances/{own.id}", submitter_token)
    assert own_detail.status_code == 200
    diagram = own_detail.get_json()["bpmn_xml"]
    for shape in ('id="Task_Calc"', 'id="Flow_1"', "conditionExpression"):
        assert shape in diagram
    for logic in ("secret_total", "amount", "spiffworkflow", "_secret", "extensionElements"):
        assert logic not in diagram

    rows = get("/v1.0/m8flow/process-instances", admin_token).get_json()["results"]
    assert {row["id"] for row in rows} == {own.id, other.id}
    assert get(other_url, admin_token).status_code == 200
    full = get(f"/v1.0/m8flow/process-instances/{own.id}", admin_token).get_json()["bpmn_xml"]
    assert full == _DIAGRAM_WITH_LOGIC_XML


def test_submitter_gets_no_diagram_when_the_bpmn_does_not_parse(client, db_session):
    """the diagram-only read fails closed -- never the raw source."""
    submitter, token = _login_user(
        client, db_session, username="submitter-651", groups=["t1:submitter"], tenant_id="t1"
    )
    own = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=submitter.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
    )
    _seed_definition_with_tasks(
        db_session, tenant_id="t1", process_instance=own, bpmn_xml="<definitions raw_secret"
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-instances/{own.id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    assert response.get_json()["bpmn_xml"] is None


def test_multi_org_user_instance_scope_follows_the_active_tenant_role(client, db_session):
    """AGENTS.md multi-organization case: tenant-admin in t1, submitter in t2.
    In t2 the user sees only instances they started; in t1 they see everyone's.
    Onboarding and tasks stay reachable in both organizations."""
    user, _ = _login_user(client, db_session, username="multi-534", groups=["t1:tenant-admin"], tenant_id="t1")
    user, token = _login_user(client, db_session, username="multi-534", groups=["t2:submitter"], tenant_id="t2")
    colleague_t1 = _seed_other_user(db_session, tenant_id="t1", username="colleague-534-t1")
    colleague_t2 = _seed_other_user(db_session, tenant_id="t2", username="colleague-534-t2")
    now = int(time.time())

    def seed(tenant_id, initiator_id):
        return _seed_instance(
            db_session,
            tenant_id=tenant_id,
            initiator_id=initiator_id,
            process_model_identifier="finance/invoice-approval",
            start=now,
        )

    own_t2, other_t2 = seed("t2", user.id), seed("t2", colleague_t2.id)
    own_t1, other_t1 = seed("t1", user.id), seed("t1", colleague_t1.id)
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    def switch_to(tenant_id):
        # What tenant selection does: re-point the membership, then send the cookie.
        ensure_membership(db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id))
        db_session.commit()
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)

    def listed_ids():
        return {row["id"] for row in client.get("/v1.0/m8flow/process-instances", headers=headers).get_json()["results"]}

    switch_to("t2")
    assert listed_ids() == {own_t2.id}
    assert client.get(f"/v1.0/m8flow/process-instances/{other_t2.id}", headers=headers).status_code == 404
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200

    switch_to("t1")
    assert listed_ids() == {own_t1.id, other_t1.id}
    assert client.get(f"/v1.0/m8flow/process-instances/{other_t1.id}", headers=headers).status_code == 200
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200


def test_editor_and_viewer_read_only_instances_they_started(client, db_session):
    """editor and viewer are own-instance readers like submitter:
    list, filters, pagination, owners, Home recent and every instance URL. Tenant-admin
    keeps tenant-wide read."""
    editor, editor_token = _login_user(client, db_session, username="editor-627", groups=["t1:editor"], tenant_id="t1")
    viewer, viewer_token = _login_user(client, db_session, username="viewer-627", groups=["t1:viewer"], tenant_id="t1")
    _admin, admin_token = _login_user(
        client, db_session, username="admin-627", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    colleague = _seed_other_user(db_session, tenant_id="t1", username="colleague-627")
    now = int(time.time())

    def seed(initiator_id):
        return _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=initiator_id,
            process_model_identifier="finance/invoice-approval",
            start=now,
        )

    editor_own, viewer_own, other = seed(editor.id), seed(viewer.id), seed(colleague.id)
    db_session.commit()

    def get(url, token):
        return client.get(url, headers={"Authorization": f"Bearer {token}"})

    for token, own in ((editor_token, editor_own), (viewer_token, viewer_own)):
        listed = get("/v1.0/m8flow/process-instances?per_page=1", token).get_json()
        assert [row["id"] for row in listed["results"]] == [own.id]
        assert listed["pagination"] == {"count": 1, "total": 1, "pages": 1}
        assert get("/v1.0/m8flow/process-instances?started_by=colleague-627", token).get_json()["results"] == []
        assert get("/v1.0/m8flow/process-instances/owners", token).get_json() == {"owners": [], "owner_options": []}
        assert [row["id"] for row in get("/v1.0/m8flow/home-recent-instances", token).get_json()] == [own.id]
        assert get(f"/v1.0/m8flow/process-instances/{own.id}", token).status_code == 200
        other_url = f"/v1.0/m8flow/process-instances/{other.id}"
        for suffix in ("", "/events", "/milestones", "/completable-tasks", "/pending-tasks", "/completed-tasks"):
            assert get(other_url + suffix, token).status_code == 404, suffix
        # The legacy list route is gated on tenant-wide read: denied callers get an empty list.
        assert get("/v1.0/process-instances", token).get_json() == []

    rows = get("/v1.0/m8flow/process-instances", admin_token).get_json()["results"]
    assert {row["id"] for row in rows} == {editor_own.id, viewer_own.id, other.id}
    assert get(f"/v1.0/m8flow/process-instances/{other.id}", admin_token).status_code == 200


def test_multi_org_editor_reads_only_own_instances_in_each_organization(client, db_session):
    """AGENTS.md multi-organization case: an editor who joins a second
    organization sees only instances they started in both, and onboarding and
    tasks stay reachable after tenant selection."""
    user, _ = _login_user(client, db_session, username="multi-627", groups=["t1:editor"], tenant_id="t1")
    user, token = _login_user(client, db_session, username="multi-627", groups=["t2:editor"], tenant_id="t2")
    now = int(time.time())
    headers = {"Authorization": f"Bearer {token}"}
    own, other = {}, {}
    for tenant_id in ("t1", "t2"):
        colleague = _seed_other_user(db_session, tenant_id=tenant_id, username=f"colleague-627-{tenant_id}")
        for initiator_id, bucket in ((user.id, own), (colleague.id, other)):
            bucket[tenant_id] = _seed_instance(
                db_session,
                tenant_id=tenant_id,
                initiator_id=initiator_id,
                process_model_identifier="finance/invoice-approval",
                start=now,
            )
    db_session.commit()

    for tenant_id in ("t2", "t1"):
        # What tenant selection does: re-point the membership, then send the cookie.
        ensure_membership(db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id))
        db_session.commit()
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)

        listed = client.get("/v1.0/m8flow/process-instances", headers=headers).get_json()["results"]
        assert [row["id"] for row in listed] == [own[tenant_id].id], tenant_id
        other_url = f"/v1.0/m8flow/process-instances/{other[tenant_id].id}"
        assert client.get(other_url, headers=headers).status_code == 404, tenant_id
        assert client.get("/v1.0/onboarding", headers=headers).status_code == 200, tenant_id
        assert client.get("/v1.0/tasks", headers=headers).status_code == 200, tenant_id


def test_editor_cannot_change_or_delete_an_instance_they_did_not_start(client, db_session):
    """an own-instance reader cannot act on someone else's instance by ID
    either: suspend/resume/terminate/delete are 404, and the instance is untouched."""
    from m8flow_core.models.process_instance import ProcessInstanceModel

    _editor, editor_token = _login_user(
        client, db_session, username="editor-627-lc", groups=["t1:editor"], tenant_id="t1"
    )
    colleague = _seed_other_user(db_session, tenant_id="t1", username="colleague-627-lc")
    now = int(time.time())

    def seed(status):
        return _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=colleague.id,
            process_model_identifier="finance/invoice-approval",
            start=now,
            status=status,
        )

    running, finished = seed("running"), seed("complete")
    db_session.commit()
    headers = {"Authorization": f"Bearer {editor_token}"}

    for action in ("suspend", "resume", "terminate"):
        response = client.post(f"/v1.0/m8flow/process-instances/{running.id}/{action}", headers=headers)
        assert response.status_code == 404, action
    assert client.delete(f"/v1.0/m8flow/process-instances/{finished.id}", headers=headers).status_code == 404

    db_session.expire_all()
    assert db_session.get(ProcessInstanceModel, running.id).status == "running"
    assert db_session.get(ProcessInstanceModel, finished.id) is not None


def test_own_instance_readers_also_see_instances_assigned_to_them(client, db_session):
    """an own-instance reader sees instances they started or have a task
    assigned in (still open or already done), filters them with ``scope``, and each
    row says which. A task assigned to someone else doesn't make an instance visible."""
    admin, admin_token = _login_user(
        client, db_session, username="admin-653", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    submitter, submitter_token = _login_user(
        client, db_session, username="submitter-653", groups=["t1:submitter"], tenant_id="t1"
    )
    colleague = _seed_other_user(db_session, tenant_id="t1", username="colleague-653")
    now = int(time.time())

    def seed(initiator_id, status="user_input_required"):
        return _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=initiator_id,
            process_model_identifier="finance/invoice-approval",
            start=now,
            status=status,
        )

    assigned_open, own, unrelated, assigned_done = seed(admin.id), seed(submitter.id), seed(admin.id), seed(admin.id)
    _seed_pending_task(db_session, tenant_id="t1", process_instance_id=assigned_open.id, assignee_user_id=submitter.id)
    _seed_pending_task(
        db_session, tenant_id="t1", process_instance_id=assigned_done.id, assignee_user_id=submitter.id, completed=True
    )
    _seed_pending_task(db_session, tenant_id="t1", process_instance_id=unrelated.id, assignee_user_id=colleague.id)
    db_session.commit()

    def get(url, token):
        return client.get(url, headers={"Authorization": f"Bearer {token}"})

    def listed(query, token=submitter_token):
        body = get(f"/v1.0/m8flow/process-instances{query}", token).get_json()
        return {row["id"]: (row["started_by_me"], row["assigned_to_me"]) for row in body["results"]}

    assert listed("") == {
        assigned_open.id: (False, True),
        own.id: (True, False),
        assigned_done.id: (False, True),
    }
    assert listed("?scope=mine") == listed("")
    assert set(listed("?scope=started")) == {own.id}
    assert set(listed("?scope=assigned")) == {assigned_open.id, assigned_done.id}
    assert get("/v1.0/m8flow/process-instances?scope=bogus", submitter_token).status_code == 400

    for suffix in ("", "/events", "/pending-tasks"):
        assert get(f"/v1.0/m8flow/process-instances/{assigned_open.id}{suffix}", submitter_token).status_code == 200
        assert get(f"/v1.0/m8flow/process-instances/{unrelated.id}{suffix}", submitter_token).status_code == 404
    detail = get(f"/v1.0/m8flow/process-instances/{assigned_open.id}", submitter_token).get_json()
    assert (detail["started_by_me"], detail["assigned_to_me"]) == (False, True)

    recent = {row["id"] for row in get("/v1.0/m8flow/home-recent-instances", submitter_token).get_json()}
    assert recent == {assigned_open.id, own.id, assigned_done.id}

    # Tenant-admin still reads tenant-wide by default, and can narrow to their own.
    assert set(listed("", admin_token)) == {assigned_open.id, own.id, unrelated.id, assigned_done.id}
    assert set(listed("?scope=started", admin_token)) == {assigned_open.id, unrelated.id, assigned_done.id}
    assert listed("?scope=assigned", admin_token) == {}


def test_an_assigned_editor_cannot_change_an_instance_they_did_not_start(client, db_session):
    """Being assigned a task makes an instance readable, not manageable: suspend,
    resume, terminate and delete stay with the starter (and tenant-wide roles)."""
    admin, _admin_token = _login_user(
        client, db_session, username="admin-653-lc", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    editor, editor_token = _login_user(
        client, db_session, username="editor-653-lc", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    running = _seed_instance(
        db_session, tenant_id="t1", initiator_id=admin.id, process_model_identifier="finance/x", start=now,
        status="user_input_required",
    )
    _seed_pending_task(db_session, tenant_id="t1", process_instance_id=running.id, assignee_user_id=editor.id)
    db_session.commit()
    headers = {"Authorization": f"Bearer {editor_token}"}

    assert client.get(f"/v1.0/m8flow/process-instances/{running.id}", headers=headers).status_code == 200
    for action in ("suspend", "terminate"):
        response = client.post(f"/v1.0/m8flow/process-instances/{running.id}/{action}", headers=headers)
        assert response.status_code == 404, action
    assert client.delete(f"/v1.0/m8flow/process-instances/{running.id}", headers=headers).status_code == 404


def _cancel(client, token, instance_id, body=None):
    return client.post(
        f"/v1.0/m8flow/process-instances/{instance_id}/cancel",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_editor_cancels_instance_with_reason_shown_in_history(client, db_session):
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    user, token = _login_user(
        client, db_session, username="editor-cancel", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = _cancel(client, token, instance.id, {"reason": "  Customer withdrew the case  "})

    assert response.status_code == 200
    assert response.get_json() == {"id": instance.id, "status": "cancelled"}
    rows = db_session.query(ProcessInstanceCancellationModel).filter_by(process_instance_id=instance.id).all()
    assert [(row.m8f_tenant_id, row.user_id, row.reason) for row in rows] == [
        ("t1", user.id, "Customer withdrew the case")
    ]
    events = client.get(
        f"/v1.0/m8flow/process-instances/{instance.id}/events",
        headers={"Authorization": f"Bearer {token}"},
    ).get_json()
    requested = [e for e in events["results"] if e["event_type"] == "process_instance_cancel_requested"]
    assert [(e["reason"], e["user"]) for e in requested] == [("Customer withdrew the case", "editor-cancel")]
    assert "process_instance_cancelled" in {e["event_type"] for e in events["results"]}

    # A repeated cancel is a no-op and keeps the single reason row.
    again = _cancel(client, token, instance.id, {"reason": "second"})
    assert again.status_code == 200
    assert again.get_json()["status"] == "cancelled"
    assert db_session.query(ProcessInstanceCancellationModel).filter_by(process_instance_id=instance.id).count() == 1


def test_cancel_without_body(client, db_session):
    user, token = _login_user(
        client, db_session, username="editor-cancel-no-body", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-instances/{instance.id}/cancel",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "cancelled"


@pytest.mark.parametrize("status", ["suspended", "complete", "error", "terminated"])
def test_cancel_suspended_or_finished_instance_is_409(client, db_session, status):
    user, token = _login_user(
        client, db_session, username=f"editor-cancel-{status}", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status=status,
    )
    db_session.commit()

    response = _cancel(client, token, instance.id, {"reason": "too late"})

    assert response.status_code == 409
    assert response.get_json()["error_code"] == "invalid_state"
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    assert db_session.query(ProcessInstanceCancellationModel).filter_by(process_instance_id=instance.id).count() == 0


@pytest.mark.parametrize("reason", [42, "x" * 2001])
def test_cancel_rejects_invalid_reason(client, db_session, reason):
    user, token = _login_user(
        client, db_session, username="editor-cancel-reason", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()

    response = _cancel(client, token, instance.id, {"reason": reason})

    assert response.status_code == 400
    db_session.expire_all()
    assert db_session.get(type(instance), instance.id).status == "waiting"


@pytest.mark.parametrize("group", ["viewer", "reviewer", "submitter"])
def test_non_lifecycle_roles_cannot_cancel_and_permissions_check_says_so(client, db_session, group):
    _editor, editor_token = _login_user(
        client, db_session, username=f"editor-cancel-check-{group}", groups=["t1:editor"], tenant_id="t1"
    )
    user, token = _login_user(
        client, db_session, username=f"{group}-cancel", groups=[f"t1:{group}"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()
    target = "/process-instances/{id}/cancel"

    def can_cancel(auth_token):
        checked = client.post(
            "/v1.0/permissions-check",
            json={"requests_to_check": {target: ["POST"]}},
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        return checked.get_json()["results"][target]["POST"]

    assert can_cancel(token) is False
    response = _cancel(client, token, instance.id)
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"
    assert can_cancel(editor_token) is True


def test_editor_cannot_cancel_another_tenants_instance(client, db_session):
    other_user, _ = _login_user(
        client, db_session, username="editor-cancel-t2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=other_user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()
    _user, token = _login_user(
        client, db_session, username="editor-cancel-t1", groups=["t1:editor"], tenant_id="t1"
    )

    response = _cancel(client, token, other.id, {"reason": "not mine"})

    assert response.status_code == 404
    db_session.expire_all()
    assert db_session.get(type(other), other.id).status == "waiting"


def test_cancelled_instance_can_be_deleted_with_its_reason(client, db_session):
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    user, token = _login_user(
        client, db_session, username="editor-cancel-delete", groups=["t1:editor"], tenant_id="t1"
    )
    instance = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
        status="waiting",
    )
    db_session.commit()
    assert _cancel(client, token, instance.id, {"reason": "duplicate"}).status_code == 200

    response = client.delete(
        f"/v1.0/m8flow/process-instances/{instance.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert db_session.query(ProcessInstanceCancellationModel).filter_by(process_instance_id=instance.id).count() == 0


_UNDO_NEEDS_GATEWAY = """<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" id="defs"
 targetNamespace="urn:m8flow:test"><process id="stuck_refund" isExecutable="true">
<startEvent id="Opened"/><scriptTask id="Charge"><script>paid = True</script></scriptTask>
<boundaryEvent id="ChargeUndo" attachedToRef="Charge" cancelActivity="false"><compensateEventDefinition/></boundaryEvent>
<scriptTask id="Refund" isForCompensation="true"><script>refunded = gateway_ready</script></scriptTask>
<association id="ChargeLink" associationDirection="One" sourceRef="ChargeUndo" targetRef="Refund"/>
<manualTask id="Approve"/><endEvent id="Closed"/>
<sequenceFlow id="f1" sourceRef="Opened" targetRef="Charge"/>
<sequenceFlow id="f2" sourceRef="Charge" targetRef="Approve"/>
<sequenceFlow id="f3" sourceRef="Approve" targetRef="Closed"/></process></definitions>"""


def test_failed_undo_reports_an_incomplete_cancel_and_keeps_the_reason(client, db_session):
    from m8flow_core import api

    from m8flow_backend import workflow
    from m8flow_backend.models.process_instance_cancellation import ProcessInstanceCancellationModel

    editor, token = _login_user(
        client, db_session, username="editor-stuck-cancel", groups=["t1:editor"], tenant_id="t1"
    )
    definition = workflow.import_definition(
        db_session, tenant_id="t1", user_id=editor.id,
        bpmn_identifier="orders/stuck-refund", source_bpmn_xml=_UNDO_NEEDS_GATEWAY,
    )
    instance_id = api.execute_command(db_session, api.InitializeProcessInstanceFromDefinitionCommand(
        tenant_id="t1", bpmn_process_definition_id=definition.id, process_initiator_id=editor.id,
    )).id
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}
    path = f"/v1.0/m8flow/process-instances/{instance_id}"

    failed = _cancel(client, token, instance_id, {"reason": "customer withdrew"})
    assert failed.status_code == 500
    assert failed.get_json()["error_code"] == "compensation_failed"
    db_session.expire_all()
    rows = db_session.query(ProcessInstanceCancellationModel).filter_by(process_instance_id=instance_id).all()
    assert [row.reason for row in rows] == ["customer withdrew"]
    detail = client.get(path, headers=headers).get_json()
    assert (detail["status"], detail["has_failed_cancel"]) == ("error", True)

    # Retry compensation is the way to finish it; terminate stays refused.
    assert client.post(f"{path}/terminate", headers=headers).status_code == 409

    # The list and its filter tell it apart from any other errored instance.
    other = _seed_instance(
        db_session, tenant_id="t1", initiator_id=editor.id,
        process_model_identifier="finance/other", start=int(time.time()), status="error",
    )
    db_session.commit()

    def listed(**filters):
        response = client.get(
            "/v1.0/m8flow/process-instances", headers=headers, query_string={"status": "error", **filters}
        )
        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        assert body["pagination"]["total"] == len(body["results"])
        return {row["id"]: row["has_failed_cancel"] for row in body["results"]}

    assert listed() == {instance_id: True, other.id: False}
    assert listed(has_failed_cancel="true") == {instance_id: True}
    assert listed(has_failed_cancel="false") == {other.id: False}
    bad = client.get("/v1.0/m8flow/process-instances?has_failed_cancel=maybe", headers=headers)
    assert bad.status_code == 400

    # A retry that finishes the cancel clears the flag everywhere.
    api.execute_command(db_session, api.UpsertProcessInstanceMetadataCommand(
        "t1", instance_id, "gateway_ready", "true", datetime.now(UTC),
    ))
    db_session.commit()
    retried = client.post(f"{path}/retry", headers=headers)
    assert retried.status_code == 200, retried.get_json()
    db_session.expire_all()
    detail = client.get(path, headers=headers).get_json()
    assert (detail["status"], detail["has_failed_cancel"]) == ("cancelled", False)
    assert listed(has_failed_cancel="true") == {}
