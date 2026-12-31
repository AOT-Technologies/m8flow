# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""BPMN lane assignment: core's deterministic lane ids against host lane groups."""

from __future__ import annotations

import pytest

from .support import FIXTURES, SERVICE, new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

MODEL = "requests/submit"
LANE = "Submitters"


def _titles(tenant_id: str, user_id: int) -> list[str]:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return [t.task_title for t in workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)]


def test_lane_task_reaches_lane_members_only_and_a_late_joiner_after_reconcile():
    from m8flow_core.models.work_item import WorkItemModel
    from m8flow_core.models.work_item_user import WorkItemUserModel

    from m8flow_backend import identity, workflow

    tenant_id = new_tenant_id("lane")
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        member = provision_member(session, tenant_id=tenant_id, role="submitter", name="member", lanes=(LANE,))
        outsider = provision_member(session, tenant_id=tenant_id, role="submitter", name="outsider")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture="submitters_lane.bpmn")
    with tenant_session(tenant_id) as session:
        instance = workflow.start(session, tenant_id=tenant_id, user_id=editor.id, process_model_identifier=MODEL)

    assert _titles(tenant_id, member.id) == ["Submit Request"]
    assert _titles(tenant_id, outsider.id) == []
    assert _titles(tenant_id, editor.id) == []  # starting does not put the starter in the lane

    # The outsider joins the lane after the task materialized.
    with tenant_session(tenant_id) as session:
        identity.sync_lane_groups(
            session, user=session.merge(outsider), tenant_id=tenant_id, lane_group_identifiers=[LANE]
        )
    with tenant_session(tenant_id) as session:
        first = workflow.reconcile_pending_tasks_for_user(session, tenant_id=tenant_id, user_id=outsider.id)
    with tenant_session(tenant_id) as session:
        second = workflow.reconcile_pending_tasks_for_user(session, tenant_id=tenant_id, user_id=outsider.id)
    assert [item.process_instance_id for item in first] == [instance.id]
    assert second == []
    assert _titles(tenant_id, outsider.id) == ["Submit Request"]

    with tenant_session(tenant_id) as session:
        work_item = session.query(WorkItemModel).filter_by(process_instance_id=instance.id).one()
        assignees = {
            (row.user_id, row.added_by)
            for row in session.query(WorkItemUserModel).filter_by(work_item_id=work_item.id)
        }
        assert work_item.lane_assignment_id == workflow.api.resolve_lane_assignment_id(LANE, tenant_id)
        assert work_item.actual_owner_id is None
    assert (outsider.id, "lane_assignment") in assignees
    assert member.id in {user_id for user_id, _ in assignees}


def test_a_named_lane_owner_owns_only_the_task_they_are_named_for():
    """``lane_owners`` must not enrol the user in the lane: a later task of the
    same lane, in another process, belongs to the lane's members only."""
    from m8flow_backend import workflow

    tenant_id = new_tenant_id("lane-named")
    named_model = "requests/named"
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        member = provision_member(session, tenant_id=tenant_id, role="submitter", name="member", lanes=(LANE,))
        named = provision_member(session, tenant_id=tenant_id, role="submitter", name="named")
        plain = (FIXTURES / "submitters_lane.bpmn").read_text(encoding="utf-8")
        flow = '<bpmn:sequenceFlow id="flow1" sourceRef="start" targetRef="submit" />'
        assert flow in plain
        naming = plain.replace(
            flow,
            f"""<bpmn:scriptTask id="name_owner"><bpmn:script>lane_owners = {{"{LANE}": ["{named.username}"]}}</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:sequenceFlow id="flow0" sourceRef="start" targetRef="name_owner" />
    <bpmn:sequenceFlow id="flow1" sourceRef="name_owner" targetRef="submit" />""",
        ).replace("submitters_lane", "named_lane")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture="", xml=plain)
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=named_model, fixture="", xml=naming)

    def owned(user_id: int) -> list[int]:
        with tenant_session(tenant_id) as session:
            workflow.reconcile_pending_tasks_for_user(session, tenant_id=tenant_id, user_id=user_id)
        with tenant_session(tenant_id) as session:
            tasks = workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
            return sorted(task.process_instance_id for task in tasks)

    started = []
    for model in (named_model, MODEL):
        with tenant_session(tenant_id) as session:
            started.append(
                workflow.start(session, tenant_id=tenant_id, user_id=editor.id, process_model_identifier=model).id
            )

    assert owned(named.id) == started[:1]
    assert owned(member.id) == started


def test_same_lane_name_in_another_tenant_does_not_receive_the_task():
    from m8flow_backend import workflow

    tenant_a = new_tenant_id("lane-a")
    tenant_b = new_tenant_id("lane-b")
    with tenant_session(tenant_b) as session:
        other = provision_member(session, tenant_id=tenant_b, role="submitter", lanes=(LANE,))
    with tenant_session(tenant_a) as session:
        editor = provision_member(session, tenant_id=tenant_a, role="editor")
        save_model(session, tenant_id=tenant_a, user_id=editor.id, path=MODEL, fixture="submitters_lane.bpmn")
    with tenant_session(tenant_a) as session:
        workflow.start(session, tenant_id=tenant_a, user_id=editor.id, process_model_identifier=MODEL)

    assert workflow.api.resolve_lane_assignment_id(LANE, tenant_a) != workflow.api.resolve_lane_assignment_id(
        LANE, tenant_b
    )
    assert _titles(tenant_b, other.id) == []
    with tenant_session(tenant_b) as session:
        assert workflow.reconcile_pending_tasks_for_user(session, tenant_id=tenant_b, user_id=other.id) == []


def test_requests_follow_directory_lane_changes_under_row_level_security(monkeypatch):
    """The task cleanup and reconcile must run after the tenant is bound: before
    that, row-level security hides every work item and they silently do nothing."""
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.integrations.auth.base.models import Membership, TenantRef, VerifiedClaims

    tenant_id = new_tenant_id("lane-http")
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        save_model(session, tenant_id=tenant_id, user_id=editor.id, path=MODEL, fixture="submitters_lane.bpmn")
        workflow.start(session, tenant_id=tenant_id, user_id=editor.id, process_model_identifier=MODEL)

    ref = TenantRef(id=tenant_id, alias=tenant_id)
    lanes: list[str] = []
    organizations = [ref]

    class Provider:
        def verify_token(self, token):
            return VerifiedClaims(
                subject=editor.service_id,
                issuer=SERVICE,
                username=editor.username,
                memberships=[Membership(tenant_ref=ref)],
                jwt_claims={"sub": editor.service_id, "iss": SERVICE},
            )

        def list_memberships(self, *, username):
            return [
                Membership(tenant_ref=org, roles=["editor"], groups=list(lanes), roles_complete=True)
                for org in organizations
            ]

        def is_master_issuer(self, claims):
            return False

    monkeypatch.setattr("m8flow_backend.integrations.auth.get_auth_provider", Provider)
    # provision_member already imported the grants; only the seed marker is missing.
    monkeypatch.setattr("m8flow_backend.identity.tenant_permission_seed_current", lambda *_a, **_k: True)
    token = jwt.encode(
        {"sub": editor.service_id, "iss": SERVICE, "exp": int(time.time()) + 600},
        rsa.generate_private_key(public_exponent=65537, key_size=2048),
        algorithm="RS256",
    )

    with create_app().test_client() as client:
        client.cookies.set("m8flow_selected_tenant", tenant_id)

        def tasks() -> int:
            response = client.get("/v1.0/tasks", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200, response.text
            return len(response.json())

        assert tasks() == 0
        lanes.append(LANE)
        assert tasks() == 1
        lanes.clear()
        assert tasks() == 0
        lanes.append(LANE)
        assert tasks() == 1
        organizations.clear()
        left = client.get("/v1.0/tasks", headers={"Authorization": f"Bearer {token}"})
        assert (left.status_code, left.json()["error_code"]) == (400, "tenant_override_forbidden")
