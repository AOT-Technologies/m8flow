# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Save, publish and execute signal gateway races through the host."""

import pytest

from integration.signal_gateway_support import (
    complete,
    exercise_gateway,
    exercise_message_gateway,
    exercise_signal_tenant_isolation,
    pending,
    start_gateway,
    start_message_gateway,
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


@pytest.mark.parametrize("winner", ["signal", "message"])
def test_signal_message_gateway_winner_only(client, winner):
    exercise_message_gateway(start_message_gateway(), winner)


def test_signal_gateway_delivery_is_tenant_isolated(client):
    exercise_signal_tenant_isolation()


@pytest.mark.parametrize("operation", ["legacy_save", "versioned_create", "versioned_publish"])
def test_gateway_save_and_publish_reject_multiple_timer_branches(client, operation):
    from xml.etree import ElementTree

    from integration.support import FIXTURES

    from m8flow_backend import catalog
    from m8flow_backend.catalog import versioned, versions
    from m8flow_backend.errors import ApiError

    valid_xml = (FIXTURES / "signal_timer_gateway.bpmn").read_text(encoding="utf-8")
    # Add a second timer on the existing gateway.
    root = ElementTree.fromstring(valid_xml)
    bpmn = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
    process = root.find(bpmn + "process")
    gateway = process.find(bpmn + "eventBasedGateway")
    ElementTree.SubElement(process, bpmn + "sequenceFlow", {
        "id": "extra_flow", "sourceRef": gateway.get("id"), "targetRef": "extra_timer",
    })
    event = ElementTree.SubElement(process, bpmn + "intermediateCatchEvent", {"id": "extra_timer"})
    timer = ElementTree.SubElement(event, bpmn + "timerEventDefinition")
    ElementTree.SubElement(timer, bpmn + "timeDuration").text = "'PT1M'"
    xml = ElementTree.tostring(root, encoding="unicode")
    tenant_id = new_tenant_id("invalid-timer-gateway")
    with tenant_session(tenant_id) as session:
        user = provision_member(session, tenant_id=tenant_id, role="editor")
        if operation == "versioned_publish":
            model = versioned.create(
                session, tenant_id, "events/invalid", name="Invalid race", files={"race.bpmn": valid_xml.encode()}
            )
            # Emulate an unsupported draft saved before this validation existed.
            versions.replace_working(model, versions.snapshot({"race.bpmn": xml.encode()}))
        with pytest.raises(ApiError, match="at most one timer") as error:
            if operation == "legacy_save":
                catalog.save(session, tenant_id=tenant_id, user_id=user.id, path="events/invalid", xml=xml)
            elif operation == "versioned_create":
                versioned.create(
                    session, tenant_id, "events/invalid", name="Invalid race", files={"race.bpmn": xml.encode()}
                )
            else:
                versioned.publish(session, model, user_id=user.id, username=user.username)
        assert error.value.error_code == "unsupported_bpmn"
        assert error.value.status_code == 400
        if operation == "versioned_publish":
            assert model.status == "draft"
            assert model.latest_version is None
