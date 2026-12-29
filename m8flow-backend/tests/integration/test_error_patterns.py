# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The error-handling patterns of docs/how-to/handle-errors.md, on real core and Postgres."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa

from .support import new_tenant_id, provision_member, save_model, tenant_session
from .test_error_escalation_events import _flow, _script
from .test_service_tasks import connector_proxy  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("host_db")

SAMPLES = Path(__file__).resolve().parents[3] / "docs/examples/error-handling"
MODEL = "errors/model"
CHILD_MODEL = "errors/child"


def _bpmn(body: str, *, code: str | None = "FAILED", process_id: str = "ErrorPattern") -> str:
    error_code = f' errorCode="{code}"' if code else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
    xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" id="Defs" targetNamespace="x">
  <bpmn:error id="Caught" name="Order failed"{error_code}><bpmn:extensionElements>
    <spiffworkflow:variableName>failure</spiffworkflow:variableName>
  </bpmn:extensionElements></bpmn:error>
  <bpmn:error id="Thrown" name="Order failed" errorCode="FAILED" />
  <bpmn:process id="{process_id}" isExecutable="true">{body}</bpmn:process>
</bpmn:definitions>"""


FAILING_SCRIPT = _script("Work", "raise BpmnError(&quot;FAILED&quot;, &quot;No stock&quot;)")
SERVICE_TASK = (
    '<bpmn:serviceTask id="Work"><bpmn:extensionElements>'
    '<spiffworkflow:serviceTaskOperator id="http/PostRequestV2"><spiffworkflow:parameters>'
    '<spiffworkflow:parameter id="url" type="str" value="&#34;https://example.test/hook&#34;" />'
    "</spiffworkflow:parameters></spiffworkflow:serviceTaskOperator></bpmn:extensionElements></bpmn:serviceTask>"
)
ERROR_END = '<bpmn:endEvent id="Fail" name="Reject"><bpmn:errorEventDefinition errorRef="Thrown" /></bpmn:endEvent>'
BOUNDARY = (
    '<bpmn:boundaryEvent id="Catch" attachedToRef="Work"><bpmn:errorEventDefinition errorRef="Caught" />'
    f'</bpmn:boundaryEvent>{_script("Handle", "handled = True")}<bpmn:endEvent id="HandledEnd" />'
    f'{_flow("c1", "Catch", "Handle")}{_flow("c2", "Handle", "HandledEnd")}'
)
EVENT_SUBPROCESS = (
    '<bpmn:subProcess id="Catch" triggeredByEvent="true">'
    '<bpmn:startEvent id="CatchStart"><bpmn:errorEventDefinition errorRef="Caught" /></bpmn:startEvent>'
    f'{_script("Handle", "handled = True")}<bpmn:endEvent id="HandledEnd" />'
    f'{_flow("c1", "CatchStart", "Handle")}{_flow("c2", "Handle", "HandledEnd")}</bpmn:subProcess>'
)


def _subprocess(work: str, *, first: str = "Work", last: str | None = "Work") -> str:
    """``work`` inside an embedded sub-process named Work."""
    inner = work.replace('id="Work"', 'id="Inner"')
    first, last = first.replace("Work", "Inner"), last and last.replace("Work", "Inner")
    end = f'<bpmn:endEvent id="InnerEnd" />{_flow("i2", last, "InnerEnd")}' if last else ""
    return (
        f'<bpmn:subProcess id="Work"><bpmn:startEvent id="InnerStart" />{inner}{end}'
        f'{_flow("i1", "InnerStart", first)}</bpmn:subProcess>'
    )


ERROR_END_SUBPROCESS = _subprocess(ERROR_END, first="Fail", last=None)


def _process(work: str, catcher: str = "") -> str:
    return (
        f'<bpmn:startEvent id="StartEvent" />{work}{_script("After", "main_done = True")}<bpmn:endEvent id="EndEvent" />'
        f'{_flow("f1", "StartEvent", "Work")}{_flow("f2", "Work", "After")}{_flow("f3", "After", "EndEvent")}{catcher}'
    )


def _run(xml: str, *, child: str | None = None) -> tuple[str, int]:
    """Start ``xml`` as an editor. Returns (tenant_id, instance_id), whether or not the start failed."""
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError
    from m8flow_core.models.process_instance import ProcessInstanceModel

    tenant_id = new_tenant_id("error-patterns")
    with tenant_session(tenant_id) as session:
        editor_id = provision_member(session, tenant_id=tenant_id, role="editor").id
        if child:
            save_model(session, tenant_id=tenant_id, user_id=editor_id, path=CHILD_MODEL, fixture="", xml=child)
        save_model(session, tenant_id=tenant_id, user_id=editor_id, path=MODEL, fixture="", xml=xml)
    try:
        with tenant_session(tenant_id) as session:
            workflow.start(session, tenant_id=tenant_id, user_id=editor_id, process_model_identifier=MODEL)
    except ApiError:
        pass
    with tenant_session(tenant_id) as session:
        return tenant_id, session.scalars(sa.select(ProcessInstanceModel.id)).one()


def _detail(tenant_id: str, instance_id: int) -> tuple[dict, dict[str, dict]]:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        detail = workflow.get_instance_detail_for_designer(session, tenant_id=tenant_id, process_instance_id=instance_id)
    return detail, {task["bpmn_identifier"]: task for task in detail["tasks"]}


def _assert_caught(run: tuple[str, int], *, code: str, message: str, failed: str, catcher: str = "Catch") -> None:
    """The handler ran instead of the main path; the failed task and its catcher both show the error."""
    from m8flow_backend import workflow

    detail, tasks = _detail(*run)
    assert detail["status"] == "complete"
    assert detail["error_message"] is None
    assert tasks["Handle"]["state"] == "COMPLETED"
    assert tasks.get("After", {}).get("state") != "COMPLETED"
    for name in {failed, catcher} & set(tasks):
        error = tasks[name]["error"]
        assert (error["code"], error["task_id"]) == (code, failed)
        assert message in error["message"]
        assert datetime.fromisoformat(error["time"]).tzinfo
        assert "response_body" not in error
    assert catcher in tasks
    with tenant_session(run[0]) as session:
        handled = workflow.get_instance_task_for_designer(
            session, tenant_id=run[0], process_instance_id=run[1], task_guid=tasks["Handle"]["guid"]
        )
    assert handled["data"]["failure"]["code"] == code
    assert message in handled["data"]["failure"]["message"]


def _assert_failed(run: tuple[str, int], *, failed: str, message: str, code: str | None = None) -> dict:
    """Nothing caught it: the instance is in Error and says why."""
    detail, tasks = _detail(*run)
    assert detail["status"] == "error"
    assert message in detail["error_message"]
    assert tasks[failed]["state"] == "ERROR"
    assert tasks[failed]["error"]["code"] == code
    assert message in tasks[failed]["error"]["message"]
    assert tasks.get("Handle", {}).get("state") != "COMPLETED"
    return tasks[failed]


def test_1_script_error_is_caught_on_the_task():
    _assert_caught(_run(_bpmn(_process(FAILING_SCRIPT, BOUNDARY))), code="FAILED", message="No stock", failed="Work")


def test_2_connector_error_code_is_caught_on_the_task(connector_proxy):  # noqa: F811
    connector_proxy.error_code = "HttpError404"
    run = _run(_bpmn(_process(SERVICE_TASK, BOUNDARY), code="HttpError404"))
    _assert_caught(run, code="HttpError404", message="HTTP 404", failed="Work")


@pytest.mark.parametrize("catch_code", ["ConnectorTimeout", None, "HttpError404"])
def test_3_connector_timeout(connector_proxy, monkeypatch, catch_code):  # noqa: F811
    monkeypatch.setenv("M8FLOW_BACKEND_CONNECTOR_PROXY_TIMEOUT_SECONDS", "0.5")
    connector_proxy.delay = 1.5
    run = _run(_bpmn(_process(SERVICE_TASK, BOUNDARY), code=catch_code))
    if catch_code == "HttpError404":
        _assert_failed(run, failed="Work", message="did not respond within 0.5s", code="ConnectorTimeout")
    else:
        _assert_caught(run, code="ConnectorTimeout", message="did not respond within 0.5s", failed="Work")


def test_4_error_inside_a_subprocess_is_caught_on_the_subprocess():
    run = _run(_bpmn(_process(_subprocess(FAILING_SCRIPT), BOUNDARY)))
    _assert_caught(run, code="FAILED", message="No stock", failed="Inner")


def test_5_error_inside_a_called_process_is_caught_on_the_call_activity():
    child = _bpmn(_process(FAILING_SCRIPT), process_id="ErrorPatternChild")
    call = '<bpmn:callActivity id="Work" calledElement="ErrorPatternChild" />'
    detail, tasks = _detail(*_run(_bpmn(_process(call, BOUNDARY)), child=child))
    assert detail["status"] == "complete"
    assert tasks["Handle"]["state"] == "COMPLETED"
    assert (tasks["Catch"]["error"]["code"], tasks["Catch"]["error"]["message"]) == ("FAILED", "No stock")


@pytest.mark.parametrize("catcher", [BOUNDARY, EVENT_SUBPROCESS], ids=["boundary", "event-subprocess"])
def test_6_error_end_event_is_caught_by_the_nearest_catcher(catcher):
    run = _run(_bpmn(_process(ERROR_END_SUBPROCESS, catcher)))
    _assert_caught(run, code="FAILED", message="Order failed", failed="Fail")


@pytest.mark.parametrize("work", [FAILING_SCRIPT, _subprocess(FAILING_SCRIPT)], ids=["process", "in-subprocess"])
def test_7_event_subprocess_catches_errors_from_its_process(work):
    failed = "Inner" if "Inner" in work else "Work"
    _assert_caught(_run(_bpmn(_process(work, EVENT_SUBPROCESS))), code="FAILED", message="No stock", failed=failed)


@pytest.mark.parametrize(
    ("work", "failed", "message", "code"),
    [
        pytest.param(FAILING_SCRIPT, "Work", "No stock", "FAILED", id="wrong-code"),
        pytest.param(ERROR_END_SUBPROCESS, "Fail", "'FAILED' was not caught", "FAILED", id="error-end-event"),
        pytest.param(_script("Work", "1 / 0"), "Work", "division by zero", None, id="script-bug"),
    ],
)
@pytest.mark.parametrize("catcher", [BOUNDARY, EVENT_SUBPROCESS], ids=["boundary", "event-subprocess"])
def test_8_uncaught_error_puts_the_instance_into_error(work, failed, message, code, catcher):
    # A script bug has no code, so not even a catch-all takes it.
    catch_code = None if code is None else "OTHER"
    _assert_failed(_run(_bpmn(_process(work, catcher), code=catch_code)), failed=failed, message=message, code=code)


@pytest.mark.parametrize(
    ("parameter", "message"),
    [
        pytest.param('id="url" type="str" value="missing_variable"', "missing_variable", id="parameter-expression"),
        pytest.param('id="m8flow_profile" type="str" value="&#34;nope&#34;"', "No profile is configured", id="missing-profile"),
    ],
)
def test_8_configuration_errors_are_not_caught(connector_proxy, parameter, message):  # noqa: F811
    work = SERVICE_TASK.replace('id="url" type="str" value="&#34;https://example.test/hook&#34;"', parameter)
    run = _run(_bpmn(_process(work, BOUNDARY), code=None))
    _assert_failed(run, failed="Work", message=message)
    assert connector_proxy.posts == []


def test_script_failure_in_a_background_run_saves_a_readable_message():
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    sample = (SAMPLES / "background-script-failure.bpmn").read_text()
    assert "PT10S" in sample
    tenant_id, instance_id = _run(sample.replace("PT10S", "PT1S"))
    with tenant_session(tenant_id) as session:
        run_at = session.scalars(sa.select(SchedulerJobModel.run_at)).one()
    # The engine compares the timer with the real clock, whatever ``now`` says.
    time.sleep(max(0, (run_at - datetime.now(timezone.utc)).total_seconds()) + 0.2)
    with pytest.raises(ApiError):
        with tenant_session(tenant_id) as session:
            workflow.run_due(session, worker_id="integration", tenant_id=tenant_id)
    # The next poll drops the job and leaves the failure as it was.
    with tenant_session(tenant_id) as session:
        workflow.run_due(session, worker_id="integration", tenant_id=tenant_id)
        assert session.scalars(sa.select(SchedulerJobModel)).all() == []

    failed = _assert_failed((tenant_id, instance_id), failed="ImportOrders", message="The order file is empty")
    with tenant_session(tenant_id) as session:
        events = workflow.list_instance_events_for_designer(
            session, tenant_id=tenant_id, process_instance_id=instance_id
        )
    rows = events["results"] if isinstance(events, dict) else events[0] if isinstance(events, tuple) else events
    (event,) = [row for row in rows if row["event_type"] == "task_failed"]
    assert event["task_guid"] == failed["guid"]
    assert "The order file is empty" in event["error_message"]

    # Only the workflow snapshot has this message. It must survive terminate, the
    # one way a user can end an instance in Error.
    with tenant_session(tenant_id) as session:
        user_id = session.scalars(sa.select(ProcessInstanceModel.process_initiator_id)).one()
    for stop in (workflow.cancel_instance, workflow.suspend_instance):
        with pytest.raises(ApiError) as refused, tenant_session(tenant_id) as session:
            stop(session, tenant_id=tenant_id, process_instance_id=instance_id, user_id=user_id)
        assert refused.value.status_code == 409
    _assert_failed((tenant_id, instance_id), failed="ImportOrders", message="The order file is empty")
    with tenant_session(tenant_id) as session:
        workflow.terminate_instance(
            session, tenant_id=tenant_id, process_instance_id=instance_id, user_id=user_id
        )
    detail, tasks = _detail(tenant_id, instance_id)
    assert detail["status"] == "terminated"
    assert "The order file is empty" in tasks["ImportOrders"]["error"]["message"]
    with tenant_session(tenant_id) as session:
        assert workflow._failure_messages(session, tenant_id=tenant_id, process_instance_id=instance_id)[0] == {
            row["id"]: row["error_message"] for row in rows if row["error_message"]
        }


def _complete_review(tenant_id: str, user_id: int) -> None:
    from m8flow_backend import workflow

    with tenant_session(tenant_id) as session:
        (item,) = workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id)
        workflow.claim(session, tenant_id=tenant_id, work_item_id=item.id, user_id=user_id)
    with tenant_session(tenant_id) as session:
        workflow.complete(session, tenant_id=tenant_id, work_item_id=item.id, user_id=user_id)


def test_uncaught_error_after_a_user_task_keeps_the_users_work():
    """Completing the task leads to the error: the completion stays, the instance goes to Error."""
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError
    from m8flow_core.models.process_instance import ProcessInstanceModel

    review = f'<bpmn:userTask id="Work" name="Review" />{ERROR_END}'
    body = f'<bpmn:startEvent id="StartEvent" />{review}{_flow("f1", "StartEvent", "Work")}{_flow("f2", "Work", "Fail")}'
    tenant_id, _ = run = _run(_bpmn(body))
    with tenant_session(tenant_id) as session:
        user_id = session.scalars(sa.select(ProcessInstanceModel.process_initiator_id)).one()

    with pytest.raises(ApiError, match="FAILED"):
        _complete_review(tenant_id, user_id)

    _assert_failed(run, failed="Fail", message="'FAILED' was not caught", code="FAILED")
    assert _detail(*run)[1]["Work"]["state"] == "COMPLETED"
    with tenant_session(tenant_id) as session:
        assert workflow.list_pending_tasks(session, tenant_id=tenant_id, user_id=user_id) == []


def test_response_body_is_only_in_the_task_data(connector_proxy):  # noqa: F811
    from m8flow_backend import workflow

    connector_proxy.error_code = "HttpError404"
    connector_proxy.body = {"customer": "private-detail"}
    tenant_id, instance_id = _run(_bpmn(_process(SERVICE_TASK)))
    task = _assert_failed((tenant_id, instance_id), failed="Work", message="HTTP 404", code="HttpError404")
    assert "private-detail" not in str({**_detail(tenant_id, instance_id)[0], "bpmn_xml": None})
    with tenant_session(tenant_id) as session:
        task_data = workflow.get_instance_task_for_designer(
            session, tenant_id=tenant_id, process_instance_id=instance_id, task_guid=task["guid"]
        )
    assert "private-detail" in task_data["error"]["response_body"]


# sample: (status, the task that failed, its error code, the task that must have run)
SAMPLE_RESULTS = {
    "script-business-error": ("complete", "CheckStock", "OUT_OF_STOCK", "RecordFailure"),
    "http-error": ("complete", "LookUpCustomer", "HttpError404", "RecordFailure"),
    "connection-failure": ("complete", "LookUpCustomer", "HTTP_CONNECT_ERROR", "RecordFailure"),
    "blocked-address": ("complete", "LookUpCustomer", "VALIDATION_ERROR", "RecordFailure"),
    "connector-timeout": ("complete", "LookUpCustomer", "ConnectorTimeout", "RecordFailure"),
    "matching-error-codes": ("complete", "TakePayment", "PAYMENT_DECLINED", "NoteStockProblem"),
    "subprocess-boundary": ("complete", "TakePayment", "PAYMENT_DECLINED", "RecordFailure"),
    "called-process": ("complete", "error_sample_called_process_child::AskBank", "CREDIT_REFUSED", "RecordFailure"),
    "error-end-event": ("complete", "Rejected", "ORDER_REJECTED", "RecordFailure"),
    "error-event-subprocess": ("complete", "TakePayment", "PAYMENT_DECLINED", "RecordFailure"),
    "nearest-handler": ("complete", "Declined", "PAYMENT_DECLINED", "RecordFailure"),
    "error-moves-up": ("complete", "StockFailed", "STOCK_ERROR", "RecordFailure"),
    "uncaught-error": ("error", "OrderFailed", "OUT_OF_STOCK", "CheckStock"),
    "uncaught-timeout": ("error", "LookUpCustomer", "ConnectorTimeout", None),
    "unknown-connector": ("error", "LookUpCustomer", None, None),
    "missing-connector-profile": ("error", "LookUpCustomer", None, None),
    "parameter-expression-error": ("error", "LookUpCustomer", None, None),
    "script-bug": ("error", "CheckStock", None, None),
}


def test_every_sample_has_an_expected_result():
    assert {path.stem for path in SAMPLES.glob("*.bpmn")} == {
        *SAMPLE_RESULTS,
        "called-process-child",
        "background-script-failure",  # tested above, with its timer
    }


@pytest.mark.parametrize("sample", SAMPLE_RESULTS)
def test_sample_ends_as_its_readme_says(connector_proxy, monkeypatch, sample):  # noqa: F811
    status, failed, code, ran = SAMPLE_RESULTS[sample]
    if code == "ConnectorTimeout":
        monkeypatch.setenv("M8FLOW_BACKEND_CONNECTOR_PROXY_TIMEOUT_SECONDS", "1")
        connector_proxy.delay = 3
    elif failed == "LookUpCustomer":
        connector_proxy.error_code = code
    child = (SAMPLES / "called-process-child.bpmn").read_text() if sample == "called-process" else None

    detail, tasks = _detail(*_run((SAMPLES / f"{sample}.bpmn").read_text(), child=child))

    assert detail["status"] == status
    if failed:
        assert tasks[failed]["error"]["code"] == code
    if ran:
        assert tasks[ran]["state"] == "COMPLETED"
    if status == "error":
        assert detail["error_message"]
        assert "OrderConfirmed" not in tasks or tasks["OrderConfirmed"]["state"] != "COMPLETED"
    assert tasks.get("WrongHandler", {}).get("state") != "COMPLETED"
