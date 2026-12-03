"""Save, publish and execute signal gateway races through the host."""

import pytest

from integration.signal_gateway_support import (
    complete,
    exercise_gateway,
    pending,
    start_gateway,
)
from integration.support import new_tenant_id, provision_member, tenant_session

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.user import UserModel

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME


@pytest.fixture(autouse=True)
def _spec_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))


@pytest.mark.parametrize("legacy", [False, True], ids=["versioned", "legacy"])
@pytest.mark.parametrize("winner", ["signal", "timer"])
def test_gateway_save_publish_and_winner_only_inbox(client, legacy, winner):
    runtime = start_gateway(legacy=legacy)
    expected = exercise_gateway(runtime, winner)
    tenant_id, user_id, instance_id = runtime
    with tenant_session(tenant_id) as session:
        token = encode_auth_token(user=session.get(UserModel, user_id))
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    response = client.get("/v1.0/tasks", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    assert {task["task_name"].removesuffix(" [child]") for task in response.json} == {
        expected
    }
    other_tenant = new_tenant_id("other-gateway")
    with tenant_session(other_tenant) as session:
        other = provision_member(session, tenant_id=other_tenant, role="editor")
        other_token = encode_auth_token(user=other)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, other_tenant)
    response = client.get(
        "/v1.0/tasks", headers={"Authorization": f"Bearer {other_token}"}
    )
    assert response.status_code == 200
    assert response.json == []
    complete(tenant_id, user_id, pending(tenant_id, user_id)[expected])
    with tenant_session(tenant_id) as session:
        assert session.get(ProcessInstanceModel, instance_id).status == "complete"
