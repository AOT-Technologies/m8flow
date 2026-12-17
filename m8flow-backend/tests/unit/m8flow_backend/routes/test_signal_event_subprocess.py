# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal event subprocesses through real host execution and authenticated inboxes."""

from collections import Counter

import pytest
from m8flow_core.models.user import UserModel

from integration.signal_event_subprocess_support import exercise_handler_lifecycle, start_handler
from integration.support import new_tenant_id, provision_member, tenant_session

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME


@pytest.fixture(autouse=True)
def _spec_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))


def _login(client, runtime):
    with tenant_session(runtime.tenant_id) as session:
        token = encode_auth_token(user=session.get(UserModel, runtime.user_id))
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, runtime.tenant_id)
    return {"Authorization": f"Bearer {token}"}


def _inbox(client, headers):
    response = client.get("/v1.0/tasks", headers=headers)
    assert response.status_code == 200, response.text
    return {task["id"]: task["task_name"].removesuffix(" [child]") for task in response.json}


@pytest.mark.parametrize("interrupting", [None, "true", "false"], ids=["default", "interrupting", "non-interrupting"])
@pytest.mark.parametrize("nested", [False, True], ids=["process", "nested"])
def test_signal_handlers_publish_run_and_reach_the_inbox(client, interrupting, nested):
    runtime = start_handler(interrupting, nested=nested)
    headers = _login(client, runtime)
    exercise_handler_lifecycle(runtime, inbox=lambda: _inbox(client, headers))


@pytest.mark.parametrize("interrupting", [None, "true", "false"], ids=["default", "interrupting", "non-interrupting"])
def test_signal_handlers_save_and_deploy_through_the_catalog(client, interrupting):
    runtime = start_handler(interrupting, legacy=True)
    assert Counter(runtime.pending().values()) == {"main": 1, "emit1": 1}
    runtime.complete(runtime.task_id("emit1"))
    assert Counter(runtime.pending().values()) == (
        {"side": 1} if runtime.interrupting else {"main": 1, "emit2": 1, "side": 1}
    )


@pytest.mark.parametrize("interrupting", [None, "true", "false"], ids=["default", "interrupting", "non-interrupting"])
@pytest.mark.parametrize("legacy", [False, True], ids=["versioned", "legacy"])
def test_signal_handler_uses_start_name_without_reference(client, interrupting, legacy):
    runtime = start_handler(interrupting, legacy=legacy, named_start=True)
    headers = _login(client, runtime)
    exercise_handler_lifecycle(runtime, inbox=lambda: _inbox(client, headers))


@pytest.mark.parametrize("interrupting", ["true", "false"], ids=["interrupting", "non-interrupting"])
def test_handler_task_http_claim_complete_and_tenant_isolation(client, interrupting):
    runtime = start_handler(interrupting)
    headers = _login(client, runtime)
    main_id = runtime.task_id("main")
    runtime.complete(runtime.task_id("emit1"))
    side_id = runtime.task_id("side")
    assert side_id in _inbox(client, headers)

    other_tenant = new_tenant_id("other-signal-handler")
    with tenant_session(other_tenant) as session:
        other = provision_member(session, tenant_id=other_tenant, role="editor")
        other_token = encode_auth_token(user=other)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, other_tenant)
    other_headers = {"Authorization": f"Bearer {other_token}"}
    assert _inbox(client, other_headers) == {}
    assert client.get(f"/v1.0/tasks/{side_id}", headers=other_headers).status_code == 404
    assert client.put(f"/v1.0/tasks/{side_id}/claim", headers=other_headers).status_code == 404
    assert client.post(f"/v1.0/tasks/{side_id}/complete", headers=other_headers, json={}).status_code == 404

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, runtime.tenant_id)
    if runtime.interrupting:
        assert main_id not in _inbox(client, headers)
        assert client.put(f"/v1.0/tasks/{main_id}/claim", headers=headers).status_code == 409
        assert client.post(f"/v1.0/tasks/{main_id}/complete", headers=headers, json={}).status_code == 409
    assert client.put(f"/v1.0/tasks/{side_id}/claim", headers=headers).status_code == 200
    assert client.post(f"/v1.0/tasks/{side_id}/complete", headers=headers, json={}).status_code == 200
    assert side_id not in _inbox(client, headers)
