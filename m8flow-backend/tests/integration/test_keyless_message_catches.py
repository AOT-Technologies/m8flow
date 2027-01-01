# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0

"""HTTP delivery to message events without a correlation key, under PostgreSQL RLS."""

import pytest
from sqlalchemy import select

from .signal_broadcast_support import publish_model
from .support import new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")
ROUTE = "/v1.0/m8flow/messages/correlate"
MODEL = "sodec/certificates"
DEFINITION = '<messageEventDefinition messageRef="certificate"/>'
WORK = (
    '<startEvent id="start"/><userTask id="work"/><endEvent id="end"/>'
    '<sequenceFlow id="a" sourceRef="start" targetRef="work"/><sequenceFlow id="b" sourceRef="work" targetRef="end"/>'
)
HANDLER = (
    '<scriptTask id="check"><script>certificate_no = received["certificateNo"]</script></scriptTask>'
    '<endEvent id="handled"/><sequenceFlow id="c" sourceRef="caught" targetRef="check"/>'
    '<sequenceFlow id="d" sourceRef="check" targetRef="handled"/>'
)


def boundary(interrupting):
    return WORK + f'<boundaryEvent id="caught" attachedToRef="work" cancelActivity="{interrupting}">{DEFINITION}</boundaryEvent>' + HANDLER


def event_subprocess(interrupting):
    return (
        WORK + '<subProcess id="handler" triggeredByEvent="true">'
        f'<startEvent id="caught" isInterrupting="{interrupting}">{DEFINITION}</startEvent>{HANDLER}</subProcess>'
    )


CATCH = (
    f'<startEvent id="start"/><intermediateCatchEvent id="caught" name="Certificat reçu">{DEFINITION}</intermediateCatchEvent>'
    '<sequenceFlow id="a" sourceRef="start" targetRef="caught"/>' + HANDLER
)
VARIANTS = {
    "catch": (CATCH, True),
    "boundary-interrupting": (boundary("true"), True),
    "boundary-non-interrupting": (boundary("false"), False),
    "event-subprocess-interrupting": (event_subprocess("true"), True),
    "event-subprocess-non-interrupting": (event_subprocess("false"), False),
}


def document(body):
    return (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="urn:sodec">'
        '<message id="certificate" name="Certificat Reçu"><extensionElements><spiffworkflow:messageVariable>received'
        "</spiffworkflow:messageVariable></extensionElements></message>"
        f'<process id="certificates" isExecutable="true">{body}</process></definitions>'
    )


def prepare(tenant_id, body):
    """Save and publish the model; return a non-admin integration user with the grant, and a denied user's token."""
    from m8flow_core.models import GroupModel, PrincipalModel

    from m8flow_backend import identity
    from m8flow_backend.auth import encode_auth_token

    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        denied = provision_member(session, tenant_id=tenant_id, role="submitter")
        principal = session.scalar(
            select(PrincipalModel).join(GroupModel).where(GroupModel.identifier == f"{tenant_id}:editor")
        )
        identity.grant(
            session, principal=principal, uri="/m8flow/messages/correlate", permission="execute", command="message.correlate",
        )
        publish_model(session, tenant_id, editor.id, MODEL, document(body))
        return editor.id, encode_auth_token(user=editor), encode_auth_token(user=denied)


def start(tenant_id, user_id):
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=MODEL).id


def status(tenant_id, instance_id):
    from m8flow_core.models import ProcessInstanceModel

    with tenant_session(tenant_id) as session:
        return session.get(ProcessInstanceModel, instance_id).status


@pytest.fixture
def send():
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    with create_app().test_client() as client:

        def post(tenant_id, token, **fields):
            client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant_id)
            body = {"messageName": "Certificat Reçu", "deliveryId": "first", "payload": {"certificateNo": "C-889"}, **fields}
            response = client.post(ROUTE, headers={"Authorization": f"Bearer {token}"}, json=body)
            return response.status_code, response.json()

        yield post


@pytest.mark.parametrize("variant", VARIANTS)
def test_instance_id_delivers_with_rbac_and_tenant_isolation(send, variant):
    from m8flow_backend import workflow

    body, interrupting = VARIANTS[variant]
    tenant, other_tenant = new_tenant_id("keyless"), new_tenant_id("keyless-other")
    user_id, token, denied_token = prepare(tenant, body)
    other_user_id, _, _ = prepare(other_tenant, body)
    target, sibling = start(tenant, user_id), start(tenant, user_id)
    foreign = start(other_tenant, other_user_id)
    sibling_status = status(tenant, sibling)

    assert send(tenant, denied_token, processInstanceId=target)[0] == 403
    code, error = send(tenant, token)
    assert (code, error["error_code"]) == (400, "validation_error")
    assert "This message needs processInstanceId" in str(error)
    # Another tenant's instance looks exactly like one that does not exist.
    hidden = send(tenant, token, processInstanceId=foreign)
    assert hidden[0] == 404
    assert hidden == send(tenant, token, processInstanceId=2147483647)

    code, receipt = send(tenant, token, processInstanceId=target)
    assert code == 200, receipt
    assert (receipt["processInstanceId"], receipt["outcome"]) == (target, "delivered")
    assert send(tenant, token, processInstanceId=target) == (200, receipt)
    assert send(tenant, token, processInstanceId=sibling)[0] == 409
    assert status(tenant, target) == ("complete" if interrupting else "user_input_required")
    assert status(tenant, sibling) == sibling_status
    with tenant_session(tenant) as session:
        open_tasks = workflow.list_pending_tasks(session, tenant_id=tenant, user_id=user_id)
        still_open = {item.process_instance_id for item in open_tasks}
    if variant != "catch":
        assert still_open == ({sibling} if interrupting else {target, sibling})

    code, again = send(tenant, token, processInstanceId=target, deliveryId="second")
    if interrupting:
        assert (code, again["error_code"]) == (409, "invalid_state")
        assert "is not active" in str(again)
    else:
        assert (code, again["outcome"]) == (200, "delivered")


def test_instance_state_decides_the_conflict(send):
    from m8flow_backend import workflow

    tenant = new_tenant_id("keyless-state")
    user_id, token, _ = prepare(tenant, CATCH)
    instance_id = start(tenant, user_id)
    ids = {"tenant_id": tenant, "process_instance_id": instance_id, "user_id": user_id}

    def refused(text, **fields):
        code, error = send(tenant, token, processInstanceId=instance_id, **fields)
        assert (code, error["error_code"]) == (409, "invalid_state"), error
        assert text in str(error)

    refused("is not waiting for message", messageName="Honoraires reçus")
    with tenant_session(tenant) as session:
        workflow.suspend_instance(session, **ids)
    refused("is suspended")
    with tenant_session(tenant) as session:
        workflow.resume_instance(session, **ids)
    # The handler script needs certificateNo, so this delivery fails after the catch.
    code, receipt = send(tenant, token, processInstanceId=instance_id, deliveryId="bad", payload={})
    assert (code, receipt["outcome"]) == (200, "workflow_error")
    refused("is in error")


def test_catch_without_a_message_cannot_be_saved():
    from m8flow_backend.errors import ApiError

    tenant = new_tenant_id("keyless-invalid")
    with pytest.raises(ApiError, match="Message event 'Certificat reçu' has no message; select one") as error:
        prepare(tenant, CATCH.replace(' messageRef="certificate"', ""))
    assert (error.value.status_code, error.value.error_code) == (400, "unsupported_bpmn")
