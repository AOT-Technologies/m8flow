# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from datetime import UTC, datetime

from m8flow_backend import workflow

TENANT = "tenant-a"
PI_ID = 700


def _user(session, *, uid, username, display_name=None):
    from m8flow_core.models.user import UserModel

    session.add(
        UserModel(
            id=uid,
            username=username,
            display_name=display_name,
            service="https://example.test/realms/m8flow",
            service_id=f"svc-{uid}",
        )
    )
    session.flush()


def _human_task(
    session,
    *,
    task_name,
    status,
    completed,
    created_at,
    actual_owner_id=None,
    completed_by_user_id=None,
    lane_name=None,
    updated_at=None,
    task_title=None,
    tenant=TENANT,
):
    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel
    from m8flow_core.models.work_item import WorkItemModel

    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=tenant,
        process_xml_digest=f"digest-{task_name}",
        bpmn_identifier=f"process-{task_name}",
        bpmn_name="Approval",
        properties_json={},
    )
    session.add(definition)
    session.flush()
    process = BpmnProcessModel(
        m8f_tenant_id=tenant,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash="",
    )
    session.add(process)
    session.flush()
    task_definition = TaskDefinitionModel(
        m8f_tenant_id=tenant,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier=task_name,
        bpmn_name=task_title or task_name,
        typename="UserTask",
        properties_json={},
    )
    session.add(task_definition)
    session.flush()
    runtime_task = TaskModel(
        guid=f"guid-{task_name}",
        m8f_tenant_id=tenant,
        bpmn_process_id=process.id,
        process_instance_id=PI_ID,
        task_definition_id=task_definition.id,
        state=status,
        properties_json={},
        json_data_hash="",
        python_env_data_hash="",
    )
    session.add(runtime_task)
    session.flush()

    ht = WorkItemModel(
        m8f_tenant_id=TENANT,
        process_instance_id=PI_ID,
        task_guid=runtime_task.guid,
        task_status=status,
        completed=completed,
        actual_owner_id=actual_owner_id,
        completed_by_user_id=completed_by_user_id,
        created_at=datetime.fromtimestamp(created_at, UTC),
        updated_at=datetime.fromtimestamp(updated_at, UTC) if updated_at is not None else None,
    )
    # WorkItem derives lane metadata from the runtime task properties.
    if lane_name:
        runtime_task.properties_json = {"lane": lane_name}
    ht.m8f_tenant_id = tenant
    session.add(ht)
    session.flush()
    return ht


def test_approval_chain_ordering_names_and_null_completer(db_session):
    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    _user(db_session, uid=2, username="manager", display_name=None)

    # Out of insert order to prove ordering is by created_at, then id.
    _human_task(
        db_session,
        task_name="manager_review",
        status="READY",
        completed=False,
        created_at=2000,
        actual_owner_id=2,
        lane_name="Manager",
    )
    _human_task(
        db_session,
        task_name="submit_claim",
        status="COMPLETED",
        completed=True,
        created_at=1000,
        completed_by_user_id=1,
        actual_owner_id=1,
        updated_at=1500,
    )
    # System-inactivated task: completed but no human owner/completer.
    _human_task(
        db_session,
        task_name="auto_step",
        status="COMPLETED",
        completed=True,
        created_at=1800,
        updated_at=1850,
    )

    chain = workflow.list_human_tasks_for_instance(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )
    assert [row["status"] for row in chain] == ["COMPLETED", "COMPLETED", "READY"]
    # First: completer/owner display name resolved.
    assert chain[0] == {
        "name": "Priya Nair",
        "status": "COMPLETED",
        "completed": True,
        "is_current": False,
        "lane_name": None,
        "completed_at": "1970-01-01T00:25:00+00:00",
    }
    # Second: system-completed -> name None, completed_at from updated_at.
    assert chain[1]["name"] is None
    assert chain[1]["completed"] is True
    assert chain[1]["completed_at"] == "1970-01-01T00:30:50+00:00"
    # Third: current task -> username fallback (no display_name), no completed_at.
    assert chain[2] == {
        "name": "manager",
        "status": "READY",
        "completed": False,
        "is_current": True,
        "lane_name": "Manager",
        "completed_at": None,
    }


def test_approval_chain_is_tenant_scoped(db_session):
    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    _human_task(
        db_session,
        task_name="mine",
        status="READY",
        completed=False,
        created_at=1000,
        actual_owner_id=1,
    )
    # Same instance id, different tenant -> must not leak.
    _human_task(
        db_session,
        task_name="theirs",
        status="READY",
        completed=False,
        created_at=1000,
        tenant="other-tenant",
    )
    db_session.flush()
    chain = workflow.list_human_tasks_for_instance(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )
    assert [row["name"] for row in chain] == ["Priya Nair"]


def test_approval_chain_reads_normalized_work_item_state(db_session):
    task = _human_task(
        db_session,
        task_name="normalized-state",
        status="READY",
        completed=False,
        created_at=1000,
        updated_at=1000,
    )
    task.task_status = "CLAIMED"
    task.completed = True
    task.updated_at = datetime.fromtimestamp(2200, UTC)
    db_session.flush()

    rows = workflow.list_human_tasks_for_instance(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )

    assert rows == [
        {
            "name": None,
            "status": "CLAIMED",
            "completed": True,
            "is_current": False,
            "lane_name": None,
            "completed_at": "1970-01-01T00:36:40+00:00",
        }
    ]


def _event(session, *, event_type, occurred_at, user_id=None, task_guid=None):
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id=TENANT,
            process_instance_id=PI_ID,
            event_type=event_type,
            occurred_at=datetime.fromtimestamp(occurred_at, UTC),
            user_id=user_id,
            task_guid=task_guid,
        )
    )
    session.flush()


def test_activity_events_ordering_actor_and_task_title(db_session):
    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    # A human task whose task_guid matches an event -> supplies task_title.
    _human_task(
        db_session,
        task_name="submit_claim",
        status="COMPLETED",
        completed=True,
        created_at=1000,
        completed_by_user_id=1,
        updated_at=1100,
        task_title="Submit Expense Claim",
    )
    from m8flow_core.models.work_item import WorkItemModel

    ht = db_session.query(WorkItemModel).filter_by(task_guid="guid-submit_claim").first()
    task_guid = ht.task_guid
    db_session.flush()

    # System event (no user), then a user+task event; insert reversed.
    _event(db_session, event_type="task_completed", occurred_at=1756000200.5, user_id=1, task_guid=task_guid)
    _event(db_session, event_type="process_instance_created", occurred_at=1756000100.0)

    events = workflow.list_instance_events(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )
    assert events == [
        {
            "event_type": "process_instance_created",
            "category": "process",
            "actor_name": None,
            "occurred_at": "2025-08-24T01:48:20+00:00",
            "task_guid": None,
            "task_title": None,
        },
        {
            "event_type": "task_completed",
            "category": "task",
            "actor_name": "Priya Nair",
            "occurred_at": "2025-08-24T01:50:00.500000+00:00",
            "task_guid": "guid-submit_claim",
            "task_title": "Submit Expense Claim",
        },
    ]


def test_activity_events_tenant_scoped(db_session):
    _event(db_session, event_type="process_instance_created", occurred_at=1.0)
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="other-tenant",
            process_instance_id=PI_ID,
            event_type="process_instance_completed",
            occurred_at=datetime.fromtimestamp(2.0, UTC),
        )
    )
    db_session.flush()
    events = workflow.list_instance_events(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )
    assert [e["event_type"] for e in events] == ["process_instance_created"]


def test_activity_events_use_native_timestamp_and_derive_missing_category(db_session):
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    event = ProcessInstanceEventModel(
        m8f_tenant_id=TENANT,
        process_instance_id=PI_ID,
        event_type="process_instance_created",
        occurred_at=datetime.fromtimestamp(1.0, UTC),
    )
    db_session.add(event)
    db_session.flush()
    event.occurred_at = datetime(2040, 1, 1, tzinfo=UTC)
    rows = workflow.list_instance_events(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )

    assert rows[0]["occurred_at"] == "2040-01-01T00:00:00+00:00"
    assert rows[0]["category"] == "process"


def test_designer_events_join_task_definition_not_human_task(db_session):
    import uuid

    from m8flow_core.models.bpmn_process import BpmnProcessModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.task import TaskModel
    from m8flow_core.models.task_definition import TaskDefinitionModel

    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=TENANT,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="Process_approval",
        properties_json={},
    )
    db_session.add(definition)
    db_session.flush()
    bpmn_process = BpmnProcessModel(
        m8f_tenant_id=TENANT,
        bpmn_process_definition_id=definition.id,
        properties_json={},
        json_data_hash=uuid.uuid4().hex,
    )
    db_session.add(bpmn_process)
    db_session.flush()
    task_def = TaskDefinitionModel(
        m8f_tenant_id=TENANT,
        bpmn_process_definition_id=definition.id,
        bpmn_identifier="Event_0jqbb0y",
        bpmn_name=None,
        typename="StartEvent",
        properties_json={},
    )
    db_session.add(task_def)
    db_session.flush()
    guid = str(uuid.uuid4())
    db_session.add(
        TaskModel(
            m8f_tenant_id=TENANT,
            guid=guid,
            bpmn_process_id=bpmn_process.id,
            process_instance_id=PI_ID,
            task_definition_id=task_def.id,
            state="COMPLETED",
            properties_json={},
            json_data_hash=uuid.uuid4().hex,
            python_env_data_hash=uuid.uuid4().hex,
        )
    )
    db_session.add(
        WorkItemModel(
            m8f_tenant_id=TENANT,
            process_instance_id=PI_ID,
            task_guid=guid,
            task_status="COMPLETED",
            completed=True,
            created_at=datetime.fromtimestamp(1000, UTC),
        )
    )
    _event(db_session, event_type="task_completed", occurred_at=2.0, user_id=1, task_guid=guid)
    _event(db_session, event_type="process_instance_created", occurred_at=1.0)

    rows = workflow.list_instance_events_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )["results"]
    assert [r["event_type"] for r in rows] == [
        "process_instance_created",
        "task_completed",
    ]
    assert rows[0]["user"] == "system"
    assert rows[0]["category"] == "process"
    assert rows[0]["bpmn_process"] is None
    assert rows[1]["user"] == "Priya Nair"
    assert rows[1]["category"] == "task"
    assert rows[1]["bpmn_process"] == "Process_approval"
    assert rows[1]["task_name"] is None
    assert rows[1]["task_identifier"] == "Event_0jqbb0y"
    assert rows[1]["task_type"] == "StartEvent"
    assert isinstance(rows[1]["id"], int)
    assert "task_title" not in rows[1]


def test_designer_events_tenant_scoped(db_session):
    _event(db_session, event_type="process_instance_created", occurred_at=1.0)
    from m8flow_core.models.process_instance_event import ProcessInstanceEventModel

    db_session.add(
        ProcessInstanceEventModel(
            m8f_tenant_id="other-tenant",
            process_instance_id=PI_ID,
            event_type="process_instance_completed",
            occurred_at=datetime.fromtimestamp(2.0, UTC),
        )
    )
    db_session.flush()
    rows = workflow.list_instance_events_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID
    )["results"]
    assert [r["event_type"] for r in rows] == ["process_instance_created"]


def test_designer_milestones_one_row_or_empty(db_session):
    import uuid

    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.process_instance import ProcessInstanceModel

    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    definition = BpmnProcessDefinitionModel(
        m8f_tenant_id=TENANT,
        process_xml_digest=uuid.uuid4().hex,
        bpmn_identifier="Process_approval",
        properties_json={},
    )
    db_session.add(definition)
    db_session.flush()
    instance = ProcessInstanceModel(
        m8f_tenant_id=TENANT,
        process_model_identifier="finance/approval",
        process_model_display_name="Approval",
        process_initiator_id=1,
        bpmn_process_definition_id=definition.id,
        status="waiting",
        started_at=datetime.fromtimestamp(1756000100, UTC),
        created_at=datetime.fromtimestamp(1756000100, UTC),
        updated_at=datetime.fromtimestamp(1756000100, UTC),
        last_milestone_bpmn_name="Approval",
    )
    db_session.add(instance)
    db_session.flush()

    rows = workflow.list_instance_milestones_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=instance.id
    )
    assert rows == [
        {
            "milestone": "Approval",
            "bpmn_process": "Process_approval",
            "started_at": "2025-08-24T01:48:20+00:00",
        }
    ]

    instance.last_milestone_bpmn_name = None
    db_session.flush()
    assert (
        workflow.list_instance_milestones_for_designer(
            db_session, tenant_id=TENANT, process_instance_id=instance.id
        )
        == []
    )


def test_completable_tasks_candidates_only_not_approval_chain(db_session):
    from m8flow_core.models.work_item_user import WorkItemUserModel

    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    _user(db_session, uid=2, username="manager", display_name="Asha")

    mine = _human_task(
        db_session,
        task_name="submit_claim",
        status="READY",
        completed=False,
        created_at=1000,
        actual_owner_id=1,
        lane_name="Submitter",
        task_title="Submit Expense Claim",
    )
    theirs = _human_task(
        db_session,
        task_name="manager_review",
        status="READY",
        completed=False,
        created_at=2000,
        actual_owner_id=2,
        lane_name="Manager",
        task_title="Manager Review",
    )
    done = _human_task(
        db_session,
        task_name="done_step",
        status="COMPLETED",
        completed=True,
        created_at=500,
        actual_owner_id=1,
        updated_at=600,
        task_title="Already done",
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=mine.id, user_id=1)
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=theirs.id, user_id=2)
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=done.id, user_id=1)
    )
    db_session.flush()

    rows = workflow.list_completable_tasks_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID, user_id=1
    )
    assert rows == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "lane_name": "Submitter",
            "waiting_for": {"type": "user", "label": "Priya Nair", "usernames": ["Priya Nair"]},
        }
    ]
    assert "name" not in rows[0]


def test_pending_tasks_waiting_for_each_assignment_type(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.work_item_user import WorkItemUserModel

    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    _user(db_session, uid=2, username="manager", display_name="Asha")
    _user(db_session, uid=3, username="ravi")
    group = GroupModel(name="Manager", identifier=f"{TENANT}:Manager")
    db_session.add(group)
    db_session.flush()

    def task(name, created_at, owners, **kwargs):
        ht = _human_task(
            db_session, task_name=name, status="READY", completed=False, created_at=created_at, **kwargs
        )
        for uid, added_by in owners:
            db_session.add(
                WorkItemUserModel(
                    m8f_tenant_id=TENANT, work_item_id=ht.id, user_id=uid, added_by=added_by
                )
            )
        return ht

    claimed = task("claimed", 1, [(2, "lane_assignment"), (3, "lane_assignment")], actual_owner_id=3)
    grouped = task("grouped", 2, [(2, "lane_assignment"), (3, "lane_assignment")], lane_name="Manager")
    grouped.lane_assignment_id = group.id
    # A lane task waits for the current members of its group.
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel

    db_session.add_all(
        UserGroupAssignmentModel(user_id=uid, group_id=group.id) for uid in (2, 3)
    )
    initiator = task("initiator", 3, [(1, "process_initiator")])
    single = task("single", 4, [(2, "lane_owner")])
    several = task("several", 5, [(2, "lane_owner"), (3, "lane_owner")])
    nobody = task("nobody", 6, [])
    db_session.flush()

    rows = workflow.list_pending_tasks_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID, user_id=1
    )
    by_id = {row["id"]: row for row in rows}
    assert [row["id"] for row in rows] == [
        claimed.id, grouped.id, initiator.id, single.id, several.id, nobody.id
    ]
    assert by_id[claimed.id]["waiting_for"] == {"type": "user", "label": "ravi", "usernames": ["ravi"]}
    assert by_id[grouped.id]["waiting_for"] == {
        "type": "group", "label": "Manager", "usernames": ["Asha", "ravi"]
    }
    assert by_id[initiator.id]["waiting_for"]["type"] == "initiator"
    assert by_id[single.id]["waiting_for"]["label"] == "Asha"
    assert by_id[several.id]["waiting_for"] == {
        "type": "users", "label": "2 users", "usernames": ["Asha", "ravi"]
    }
    assert by_id[nobody.id]["waiting_for"]["type"] == "unassigned"
    # Only the initiator task is the caller's; the others appear but can't be completed.
    assert [row["id"] for row in rows if row["can_complete"]] == [initiator.id]
    # Tasks I can complete stays strict.
    completable = workflow.list_completable_tasks_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID, user_id=1
    )
    assert [row["id"] for row in completable] == [initiator.id]


def test_completed_tasks_splits_mine_and_all_uses_title_not_owner_name(db_session):
    from m8flow_core.models.work_item_user import WorkItemUserModel

    _user(db_session, uid=1, username="priya", display_name="Priya Nair")
    _user(db_session, uid=2, username="manager", display_name="Asha")

    mine = _human_task(
        db_session,
        task_name="submit_claim",
        status="COMPLETED",
        completed=True,
        created_at=1000,
        actual_owner_id=1,
        completed_by_user_id=1,
        updated_at=1100,
        task_title="Submit Expense Claim",
    )
    theirs = _human_task(
        db_session,
        task_name="manager_review",
        status="COMPLETED",
        completed=True,
        created_at=2000,
        actual_owner_id=2,
        completed_by_user_id=2,
        updated_at=2100,
    )
    incomplete = _human_task(
        db_session,
        task_name="still_open",
        status="READY",
        completed=False,
        created_at=3000,
        actual_owner_id=1,
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=mine.id, user_id=1)
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=theirs.id, user_id=2)
    )
    db_session.add(
        WorkItemUserModel(m8f_tenant_id=TENANT, work_item_id=incomplete.id, user_id=1)
    )
    db_session.flush()

    payload = workflow.list_completed_tasks_for_designer(
        db_session, tenant_id=TENANT, process_instance_id=PI_ID, user_id=1
    )
    assert payload["completed_by_me"] == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "completed_by": "Priya Nair",
            "updated_at": "1970-01-01T00:18:20+00:00",
        }
    ]
    assert payload["all_completed"] == [
        {
            "id": mine.id,
            "task_title": "Submit Expense Claim",
            "task_name": "submit_claim",
            "completed_by": "Priya Nair",
            "updated_at": "1970-01-01T00:18:20+00:00",
        },
        {
            "id": theirs.id,
            "task_title": "manager_review",
            "task_name": "manager_review",
            "completed_by": "Asha",
            "updated_at": "1970-01-01T00:35:00+00:00",
        },
    ]
    assert "name" not in payload["all_completed"][0]
    assert payload["all_completed"][0]["completed_by"] != "submit_claim"
