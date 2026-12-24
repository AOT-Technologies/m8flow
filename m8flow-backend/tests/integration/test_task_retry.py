# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Manual task retries against the real core runtime, PostgreSQL, and RLS."""

from __future__ import annotations

import json
import threading
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from .support import new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

MODEL = "retry/integration"
HTTP_COMMAND = "http/PostRequestV2"
RETRY_URL = "https://example.test/retry"
PREVIOUS_URL = "https://example.test/previous"


@dataclass
class RetryProxy:
    responses: dict[str, deque[int]] = field(default_factory=lambda: defaultdict(deque))
    calls: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def respond(self, url: str, status: int) -> None:
        with self.lock:
            self.responses[url].append(status)


@pytest.fixture
def retry_proxy(monkeypatch):
    proxy = RetryProxy()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            self._send(
                200,
                [
                    {
                        "id": HTTP_COMMAND,
                        "parameters": [
                            {"id": "url", "type": "str", "required": True},
                            {"id": "data", "type": "any", "required": False},
                        ],
                    }
                ],
            )

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            url = request.get("url", "")
            with proxy.lock:
                proxy.calls.append(url)
                status = proxy.responses[url].popleft() if proxy.responses[url] else 200
            if status >= 400:
                self._send(status, {"error": "upstream unavailable"})
                return
            self._send(
                200,
                {
                    "command_response": {
                        "body": {"ok": True},
                        "mimetype": "application/json",
                        "http_status": 200,
                    },
                    "error": None,
                    "command_response_version": 2,
                },
            )

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    monkeypatch.setenv("M8FLOW_BACKEND_CONNECTOR_PROXY_URL", f"http://{host}:{port}")
    try:
        yield proxy
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _service_task(
    task_id: str, url: str, *, retries: int | None = None, multi_instance: bool = False
) -> str:
    manual_retries = (
        f"<m8flow:manualRetries>{retries}</m8flow:manualRetries>"
        if retries is not None
        else ""
    )
    loop = (
        '<bpmn:multiInstanceLoopCharacteristics isSequential="true">'
        "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
        "</bpmn:multiInstanceLoopCharacteristics>"
        if multi_instance
        else ""
    )
    data = "{'ok': True}"
    return (
        f'<bpmn:serviceTask id="{task_id}" name="{task_id}">{loop}'
        "<bpmn:extensionElements>"
        f"{manual_retries}"
        f'<spiffworkflow:serviceTaskOperator id="{HTTP_COMMAND}">'
        "<spiffworkflow:parameters>"
        f'<spiffworkflow:parameter id="url" type="str" value="{url}" />'
        f'<spiffworkflow:parameter id="data" type="any" value="{data}" />'
        "</spiffworkflow:parameters>"
        "</spiffworkflow:serviceTaskOperator>"
        "</bpmn:extensionElements>"
        "</bpmn:serviceTask>"
    )


def _bpmn(
    *,
    retry_limit: int | None = None,
    previous: bool = False,
    downstream_script: str | None = None,
    multi_instance: bool = False,
) -> str:
    previous_task = _service_task("Previous", PREVIOUS_URL) if previous else ""
    retry_task = _service_task(
        "RetryMe", RETRY_URL, retries=retry_limit, multi_instance=multi_instance
    )
    nodes = [
        '<bpmn:startEvent id="StartEvent" />',
        previous_task,
        '<bpmn:userTask id="Review" name="Review" />',
        retry_task,
    ]
    if downstream_script is not None:
        nodes.append(
            f'<bpmn:scriptTask id="AfterRetry"><bpmn:script>{downstream_script}</bpmn:script></bpmn:scriptTask>'
        )
    nodes.append('<bpmn:endEvent id="EndEvent" />')
    sequence = []
    source = "StartEvent"
    for index, target in enumerate(
        (["Previous"] if previous else [])
        + ["Review", "RetryMe"]
        + (["AfterRetry"] if downstream_script is not None else [])
        + ["EndEvent"]
    ):
        sequence.append(
            f'<bpmn:sequenceFlow id="flow{index}" sourceRef="{source}" targetRef="{target}" />'
        )
        source = target
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions
  xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"
  xmlns:m8flow="urn:m8flow:bpmn:extensions"
  targetNamespace="http://m8flow.example/bpmn">
  <bpmn:process id="RetryProcess" isExecutable="true">
    {"".join(nodes)}
    {"".join(sequence)}
  </bpmn:process>
</bpmn:definitions>"""


def _loop_bpmn() -> str:
    """A service task runs twice through a sequence-flow loop after Review."""
    retry_task = _service_task("RetryMe", RETRY_URL, retries=3)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions
  xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core"
  xmlns:m8flow="urn:m8flow:bpmn:extensions"
  targetNamespace="http://m8flow.example/bpmn">
  <bpmn:process id="RetryLoopProcess" isExecutable="true">
    <bpmn:startEvent id="StartEvent" />
    <bpmn:userTask id="Review" name="Review" />
    <bpmn:scriptTask id="Initialize"><bpmn:script>count = 0</bpmn:script></bpmn:scriptTask>
    {retry_task}
    <bpmn:scriptTask id="Advance"><bpmn:script>count += 1</bpmn:script></bpmn:scriptTask>
    <bpmn:exclusiveGateway id="Again" default="exit" />
    <bpmn:endEvent id="EndEvent" />
    <bpmn:sequenceFlow id="f0" sourceRef="StartEvent" targetRef="Review" />
    <bpmn:sequenceFlow id="f1" sourceRef="Review" targetRef="Initialize" />
    <bpmn:sequenceFlow id="f2" sourceRef="Initialize" targetRef="RetryMe" />
    <bpmn:sequenceFlow id="f3" sourceRef="RetryMe" targetRef="Advance" />
    <bpmn:sequenceFlow id="f4" sourceRef="Advance" targetRef="Again" />
    <bpmn:sequenceFlow id="again" sourceRef="Again" targetRef="RetryMe">
      <bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">count &lt; 2</bpmn:conditionExpression>
    </bpmn:sequenceFlow>
    <bpmn:sequenceFlow id="exit" sourceRef="Again" targetRef="EndEvent" />
  </bpmn:process>
</bpmn:definitions>"""


def _script_retry_bpmn(retries: int = 1) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions
  xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:m8flow="urn:m8flow:bpmn:extensions"
  targetNamespace="http://m8flow.example/bpmn">
  <bpmn:process id="RetryScriptProcess" isExecutable="true">
    <bpmn:startEvent id="StartEvent" />
    <bpmn:userTask id="Review" name="Review" />
    <bpmn:scriptTask id="RetryMe" name="RetryMe">
      <bpmn:extensionElements><m8flow:manualRetries>{retries}</m8flow:manualRetries></bpmn:extensionElements>
      <bpmn:script>raise RuntimeError('script remains unavailable')</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:endEvent id="EndEvent" />
    <bpmn:sequenceFlow id="f0" sourceRef="StartEvent" targetRef="Review" />
    <bpmn:sequenceFlow id="f1" sourceRef="Review" targetRef="RetryMe" />
    <bpmn:sequenceFlow id="f2" sourceRef="RetryMe" targetRef="EndEvent" />
  </bpmn:process>
</bpmn:definitions>"""


def _start_waiting(
    tenant_id: str, *, xml: str, model_id: str = MODEL
) -> tuple[int, int]:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        save_model(
            session,
            tenant_id=tenant_id,
            user_id=editor.id,
            path=model_id,
            fixture="",
            xml=xml,
        )
    with tenant_session(tenant_id) as session:
        instance = workflow.start(
            session,
            tenant_id=tenant_id,
            user_id=editor.id,
            process_model_identifier=model_id,
        )
    return editor.id, instance.id


def _review_id(tenant_id: str, user_id: int, instance_id: int) -> int:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        tasks = workflow.list_pending_tasks(
            session, tenant_id=tenant_id, user_id=user_id
        )
        task = next(task for task in tasks if task.process_instance_id == instance_id)
        workflow.claim(
            session, tenant_id=tenant_id, work_item_id=task.id, user_id=user_id
        )
        return task.id


def _fail_review(tenant_id: str, user_id: int, work_item_id: int) -> None:
    from m8flow_backend.errors import ApiError
    from m8flow_backend import workflow

    with pytest.raises(ApiError) as failure:
        with tenant_session(tenant_id) as session:
            workflow.complete(
                session,
                tenant_id=tenant_id,
                work_item_id=work_item_id,
                user_id=user_id,
                task_payload={"approved": True},
            )
    assert failure.value.error_code == "automatic_step_failed"


def _task_runs(tenant_id: str, instance_id: int, bpmn_id: str) -> list[dict[str, Any]]:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        detail = workflow.get_instance_detail_for_designer(
            session, tenant_id=tenant_id, process_instance_id=instance_id
        )
    return [
        task
        for task in detail["tasks"]
        if task["bpmn_identifier"] == bpmn_id
        or task["bpmn_identifier"].startswith(f"{bpmn_id} [")
    ]


def _retry(tenant_id: str, user_id: int, instance_id: int, task_run_id: str):
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return workflow.retry_failed_task_run(
            session,
            tenant_id=tenant_id,
            process_instance_id=instance_id,
            task_run_id=task_run_id,
            user_id=user_id,
        )


def _availability(tenant_id: str, user_id: int, instance_id: int, task_run_id: str):
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        return workflow.task_retry_availability(
            session,
            tenant_id=tenant_id,
            process_instance_id=instance_id,
            task_run_id=task_run_id,
            user_id=user_id,
        )


def _attempts(tenant_id: str, instance_id: int):
    from sqlalchemy import select
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    with tenant_session(tenant_id) as session:
        return session.execute(
            select(
                TaskRetryAttemptModel.task_run_id,
                TaskRetryAttemptModel.attempt_number,
                TaskRetryAttemptModel.outcome,
            )
            .where(
                TaskRetryAttemptModel.m8f_tenant_id == tenant_id,
                TaskRetryAttemptModel.process_instance_id == instance_id,
            )
            .order_by(TaskRetryAttemptModel.id)
        ).all()


def _instance_status(tenant_id: str, instance_id: int) -> str:
    from m8flow_core.models.process_instance import ProcessInstanceModel

    with tenant_session(tenant_id) as session:
        return session.get(ProcessInstanceModel, instance_id).status


def _user_token(tenant_id: str, user_id: int) -> str:
    from m8flow_backend.auth import encode_auth_token
    from m8flow_core.models.user import UserModel

    with tenant_session(tenant_id) as session:
        return encode_auth_token(user=session.get(UserModel, user_id))


def _fail_service_and_get_run(
    tenant_id: str,
    retry_proxy: RetryProxy,
    *,
    retries: int | None = None,
    previous: bool = False,
    downstream_script: str | None = None,
    multi_instance: bool = False,
):
    retry_proxy.respond(RETRY_URL, 500)
    if previous:
        retry_proxy.respond(PREVIOUS_URL, 200)
    user_id, instance_id = _start_waiting(
        tenant_id,
        xml=_bpmn(
            retry_limit=retries,
            previous=previous,
            downstream_script=downstream_script,
            multi_instance=multi_instance,
        ),
    )
    work_item_id = _review_id(tenant_id, user_id, instance_id)
    _fail_review(tenant_id, user_id, work_item_id)
    run = next(
        task
        for task in _task_runs(tenant_id, instance_id, "RetryMe")
        if task["state"] == "ERROR"
    )
    return user_id, instance_id, run["guid"]


def test_failed_service_task_can_be_retried_successfully_without_replaying_completed_tasks(
    retry_proxy,
):
    from m8flow_backend.errors import ApiError

    tenant_id = new_tenant_id("retry-success")
    retry_proxy.respond(RETRY_URL, 500)
    retry_proxy.respond(RETRY_URL, 200)
    retry_proxy.respond(PREVIOUS_URL, 200)
    user_id, instance_id = _start_waiting(tenant_id, xml=_bpmn(previous=True))
    work_item_id = _review_id(tenant_id, user_id, instance_id)
    _fail_review(tenant_id, user_id, work_item_id)
    failed_run = next(
        task
        for task in _task_runs(tenant_id, instance_id, "RetryMe")
        if task["state"] == "ERROR"
    )

    retried = _retry(tenant_id, user_id, instance_id, failed_run["guid"])

    assert retried.id == instance_id
    assert _instance_status(tenant_id, instance_id) == "complete"
    assert retry_proxy.calls.count(PREVIOUS_URL) == 1
    assert retry_proxy.calls.count(RETRY_URL) == 2
    previous_run = next(task for task in _task_runs(tenant_id, instance_id, "Previous"))
    assert previous_run["state"] == "COMPLETED"
    attempts = _attempts(tenant_id, instance_id)
    assert [
        (attempt.task_run_id, attempt.attempt_number, attempt.outcome)
        for attempt in attempts
    ] == [(failed_run["guid"], 1, "succeeded")]
    assert (
        _availability(tenant_id, user_id, instance_id, failed_run["guid"]).attempt_limit
        == 3
    )
    with pytest.raises(ApiError) as second_retry:
        _retry(tenant_id, user_id, instance_id, failed_run["guid"])
    assert second_retry.value.error_code == "invalid_instance_state"
    assert retry_proxy.calls.count(RETRY_URL) == 2


@pytest.mark.parametrize("api_version", ["v1.0", "v2.0"])
def test_retry_route_runs_the_real_core_retry_command(retry_proxy, api_version):
    from conftest import _ClientShim
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
    from m8flow_core.models.user import UserModel

    tenant_id = new_tenant_id(f"retry-api-{api_version}")
    user_id, instance_id, run_id = _fail_service_and_get_run(tenant_id, retry_proxy)
    retry_proxy.respond(RETRY_URL, 200)
    token = _user_token(tenant_id, user_id)
    with tenant_session(tenant_id) as session:
        username = session.get(UserModel, user_id).username

    with create_app().test_client(follow_redirects=False) as raw_client:
        client = _ClientShim(raw_client)
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
        headers = {"Authorization": f"Bearer {token}"}
        response = client.post(
            f"/{api_version}/m8flow/process-instances/{instance_id}/task-runs/{run_id}/retry",
            headers=headers,
        )
        events_response = client.get(
            f"/{api_version}/m8flow/process-instances/{instance_id}/events",
            headers=headers,
        )

    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {
        "id": instance_id,
        "status": "complete",
        "task_run_id": run_id,
    }
    assert _instance_status(tenant_id, instance_id) == "complete"
    assert [
        (attempt.task_run_id, attempt.outcome)
        for attempt in _attempts(tenant_id, instance_id)
    ] == [(run_id, "succeeded")]
    assert events_response.status_code == 200, events_response.get_json()
    retry_events = [
        event
        for event in events_response.get_json()["results"]
        if event.get("retry_attempt_number") is not None
    ]
    assert len(retry_events) == 1
    assert retry_events[0]["event_type"] == "task_retry_succeeded"
    assert retry_events[0]["retry_attempt_number"] == 1
    assert retry_events[0]["retry_outcome"] == "succeeded"
    assert retry_events[0]["user"] == username
    assert retry_events[0]["error_message"] is None


def test_retry_attempt_survives_later_variable_serialization_failure(retry_proxy):
    """A later unpersistable value must not erase a started external retry."""
    from conftest import _ClientShim
    from m8flow_backend.app import create_app
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
    from m8flow_core.models.user import UserModel

    tenant_id = new_tenant_id("retry-serialization-failure")
    user_id, instance_id, run_id = _fail_service_and_get_run(
        tenant_id,
        retry_proxy,
        retries=1,
        downstream_script="unserializable_value = {1}",
    )
    retry_proxy.respond(RETRY_URL, 200)
    token = _user_token(tenant_id, user_id)
    with tenant_session(tenant_id) as session:
        username = session.get(UserModel, user_id).username

    retry_path = (
        f"/v1.0/m8flow/process-instances/{instance_id}/task-runs/{run_id}/retry"
    )
    headers = {"Authorization": f"Bearer {token}"}
    with create_app().test_client(follow_redirects=False) as raw_client:
        client = _ClientShim(raw_client)
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
        failed_response = client.post(retry_path, headers=headers)
        assert failed_response.status_code >= 400, failed_response.get_json()

        attempts = _attempts(tenant_id, instance_id)
        assert [
            (attempt.task_run_id, attempt.attempt_number) for attempt in attempts
        ] == [(run_id, 1)]

        retry_events_response = client.get(
            f"/v1.0/m8flow/process-instances/{instance_id}/events",
            headers=headers,
        )
        assert retry_events_response.status_code == 200, (
            retry_events_response.get_json()
        )
        retry_events = [
            event
            for event in retry_events_response.get_json()["results"]
            if event.get("retry_attempt_number") is not None
        ]
        assert len(retry_events) == 1
        assert retry_events[0]["user"] == username

        second_response = client.post(retry_path, headers=headers)

    assert second_response.status_code == 409, second_response.get_json()
    assert second_response.get_json()["error_code"] == "retry_limit_reached"
    assert retry_proxy.calls.count(RETRY_URL) == 2
    assert len(_attempts(tenant_id, instance_id)) == 1


def test_script_task_retry_failure_is_recorded_by_core():
    tenant_id = new_tenant_id("retry-script-failure")
    user_id, instance_id = _start_waiting(tenant_id, xml=_script_retry_bpmn())
    work_item_id = _review_id(tenant_id, user_id, instance_id)
    _fail_review(tenant_id, user_id, work_item_id)
    failed_run = next(
        task
        for task in _task_runs(tenant_id, instance_id, "RetryMe")
        if task["state"] == "ERROR"
    )

    retry_result = _retry(tenant_id, user_id, instance_id, failed_run["guid"])
    assert retry_result.status == "error"
    availability = _availability(tenant_id, user_id, instance_id, failed_run["guid"])
    assert availability.attempts_used == 1
    assert availability.attempts[0].attempt_number == 1
    assert availability.attempts[0].outcome == "failed"
    assert _instance_status(tenant_id, instance_id) == "error"


def test_successful_retry_is_recorded_when_a_later_task_fails(retry_proxy):
    from m8flow_backend.errors import ApiError
    from m8flow_backend import workflow
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.task_retry_attempt import TaskRetryAttemptModel

    tenant_id = new_tenant_id("retry-later-failure")
    user_id, instance_id, run_id = _fail_service_and_get_run(
        tenant_id,
        retry_proxy,
        downstream_script="raise RuntimeError('downstream failed')",
    )
    retry_proxy.respond(RETRY_URL, 200)
    try:
        result = _retry(tenant_id, user_id, instance_id, run_id)
        assert result.status == "error"
    except ApiError as exc:
        # Core may surface the later automatic-step failure as an API error;
        # either way, the task retry itself should be durably successful.
        assert exc.error_code == "automatic_step_failed"

    with tenant_session(tenant_id) as session:
        instance = session.get(ProcessInstanceModel, instance_id)
        status = instance.status
        attempts = (
            session.query(
                TaskRetryAttemptModel.task_run_id,
                TaskRetryAttemptModel.outcome,
            )
            .filter_by(m8f_tenant_id=tenant_id, process_instance_id=instance_id)
            .all()
        )
        errors = workflow.list_instance_errors(
            session, tenant_id=tenant_id, process_instance_id=instance_id
        )
        events = workflow.list_instance_events_for_designer(
            session, tenant_id=tenant_id, process_instance_id=instance_id
        )["results"]
    assert status == "error"
    assert [(attempt.task_run_id, attempt.outcome) for attempt in attempts] == [
        (run_id, "succeeded")
    ]
    assert [event for event in events if event["event_type"] == "task_retry_succeeded"]
    assert any(
        event["event_type"] == "task_failed"
        and event["task_identifier"] == "AfterRetry"
        for event in events
    )
    assert errors


def test_retry_limit_is_enforced_and_zero_disables_retry(retry_proxy):
    from m8flow_backend.errors import ApiError

    one_limit_tenant = new_tenant_id("retry-limit-one")
    user_id, instance_id, run_id = _fail_service_and_get_run(
        one_limit_tenant, retry_proxy, retries=1
    )
    retry_proxy.respond(RETRY_URL, 500)
    retry_result = _retry(one_limit_tenant, user_id, instance_id, run_id)
    assert retry_result.status == "error"
    available = _availability(one_limit_tenant, user_id, instance_id, run_id)
    assert (
        available.available,
        available.attempts_used,
        available.attempts_remaining,
    ) == (False, 1, 0)
    with pytest.raises(ApiError) as limit:
        _retry(one_limit_tenant, user_id, instance_id, run_id)
    assert limit.value.error_code == "retry_limit_reached"
    assert retry_proxy.calls.count(RETRY_URL) == 2

    zero_limit_tenant = new_tenant_id("retry-limit-zero")
    user_id, instance_id, run_id = _fail_service_and_get_run(
        zero_limit_tenant, retry_proxy, retries=0
    )
    available = _availability(zero_limit_tenant, user_id, instance_id, run_id)
    assert (available.available, available.reason, available.attempts_used) == (
        False,
        "retry_limit_reached",
        0,
    )
    with pytest.raises(ApiError) as disabled:
        _retry(zero_limit_tenant, user_id, instance_id, run_id)
    assert disabled.value.error_code == "retry_limit_reached"
    assert retry_proxy.calls.count(RETRY_URL) == 3


def test_multi_instance_runs_have_independent_retry_counts(retry_proxy):
    tenant_id = new_tenant_id("retry-multi-instance")
    retry_proxy.respond(RETRY_URL, 500)
    retry_proxy.respond(RETRY_URL, 200)
    retry_proxy.respond(RETRY_URL, 500)
    retry_proxy.respond(RETRY_URL, 200)
    user_id, instance_id = _start_waiting(tenant_id, xml=_bpmn(multi_instance=True))
    work_item_id = _review_id(tenant_id, user_id, instance_id)
    _fail_review(tenant_id, user_id, work_item_id)
    first_run = next(
        task
        for task in _task_runs(tenant_id, instance_id, "RetryMe")
        if task["state"] == "ERROR"
    )

    retry_result = _retry(tenant_id, user_id, instance_id, first_run["guid"])
    assert retry_result.status == "error"

    runs = _task_runs(tenant_id, instance_id, "RetryMe")
    second_run = next(
        task
        for task in runs
        if task["guid"] != first_run["guid"] and task["state"] == "ERROR"
    )
    first_availability = _availability(
        tenant_id, user_id, instance_id, first_run["guid"]
    )
    second_availability = _availability(
        tenant_id, user_id, instance_id, second_run["guid"]
    )
    assert first_run["guid"] != second_run["guid"]
    assert first_availability.attempts_used == 1
    assert second_availability.available is True
    assert second_availability.attempts_used == 0

    _retry(tenant_id, user_id, instance_id, second_run["guid"])
    assert _instance_status(tenant_id, instance_id) == "complete"
    attempts = _attempts(tenant_id, instance_id)
    assert {
        (attempt.task_run_id, attempt.attempt_number, attempt.outcome)
        for attempt in attempts
    } == {
        (first_run["guid"], 1, "succeeded"),
        (second_run["guid"], 1, "succeeded"),
    }


def test_looped_task_runs_have_independent_retry_counts(retry_proxy):
    tenant_id = new_tenant_id("retry-loop")
    retry_proxy.respond(RETRY_URL, 500)
    retry_proxy.respond(RETRY_URL, 200)
    retry_proxy.respond(RETRY_URL, 500)
    retry_proxy.respond(RETRY_URL, 200)
    user_id, instance_id = _start_waiting(tenant_id, xml=_loop_bpmn())
    work_item_id = _review_id(tenant_id, user_id, instance_id)
    _fail_review(tenant_id, user_id, work_item_id)
    first_run = next(
        task
        for task in _task_runs(tenant_id, instance_id, "RetryMe")
        if task["state"] == "ERROR"
    )

    retry_result = _retry(tenant_id, user_id, instance_id, first_run["guid"])
    assert retry_result.status == "error"

    runs = _task_runs(tenant_id, instance_id, "RetryMe")
    second_run = next(
        task
        for task in runs
        if task["guid"] != first_run["guid"] and task["state"] == "ERROR"
    )
    assert (
        _availability(tenant_id, user_id, instance_id, first_run["guid"]).attempts_used
        == 1
    )
    assert (
        _availability(tenant_id, user_id, instance_id, second_run["guid"]).attempts_used
        == 0
    )

    _retry(tenant_id, user_id, instance_id, second_run["guid"])
    assert _instance_status(tenant_id, instance_id) == "complete"
    assert {
        (attempt.task_run_id, attempt.attempt_number, attempt.outcome)
        for attempt in _attempts(tenant_id, instance_id)
    } == {
        (first_run["guid"], 1, "succeeded"),
        (second_run["guid"], 1, "succeeded"),
    }


def test_two_concurrent_retries_accept_only_one_attempt(retry_proxy):
    tenant_id = new_tenant_id("retry-race")
    user_id, instance_id, run_id = _fail_service_and_get_run(tenant_id, retry_proxy)
    retry_proxy.respond(RETRY_URL, 200)
    start_together = threading.Barrier(2)

    def attempt_retry():
        start_together.wait(timeout=10)
        try:
            return _retry(tenant_id, user_id, instance_id, run_id)
        except Exception as exc:  # the losing request should be rejected by core
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [
            future.result(timeout=60)
            for future in (pool.submit(attempt_retry), pool.submit(attempt_retry))
        ]

    from m8flow_backend.errors import ApiError

    assert sum(not isinstance(outcome, Exception) for outcome in outcomes) == 1
    assert sum(isinstance(outcome, ApiError) for outcome in outcomes) == 1
    assert retry_proxy.calls.count(RETRY_URL) == 2
    attempts = _attempts(tenant_id, instance_id)
    assert len(attempts) == 1
    assert (
        attempts[0].attempt_number,
        attempts[0].outcome,
        attempts[0].task_run_id,
    ) == (1, "succeeded", run_id)
    assert _instance_status(tenant_id, instance_id) == "complete"
