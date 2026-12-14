# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Real host signal scenarios shared by SQLite and PostgreSQL/RLS tests."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.task import TaskModel
from m8flow_core.models.work_item import WorkItemModel

from m8flow_backend import catalog, workflow
from m8flow_backend.catalog import versioned

from .support import new_tenant_id, provision_member, tenant_session


MODEL = "events/signals"


def _flow(source: str, target: str) -> str:
    return f'<sequenceFlow id="{source}_{target}" sourceRef="{source}" targetRef="{target}" />'


def signal_model(interrupting: str | None, *, nested: bool, local_throws: bool = True) -> str:
    body = '<startEvent id="start" />'
    if local_throws:
        body += _flow("start", "split") + '<parallelGateway id="split" />'
    body += _flow("split" if local_throws else "start", "main") + '<userTask id="main" />'
    body += _flow("main", "main_end") + '<endEvent id="main_end" />'
    if local_throws:
        body += _flow("split", "emit1")
        for number in range(1, 4):
            gate, throw = f"emit{number}", f"throw{number}"
            target = f"emit{number + 1}" if number < 3 else "emit_end"
            body += f'<userTask id="{gate}" />' + _flow(gate, throw)
            body += (
                f'<intermediateThrowEvent id="{throw}"><signalEventDefinition signalRef="notice" />'
                '</intermediateThrowEvent>' + _flow(throw, target)
            )
        body += '<endEvent id="emit_end" />'
    flag = "" if interrupting is None else f' isInterrupting="{interrupting}"'
    body += (
        '<subProcess id="handler" triggeredByEvent="true">'
        f'<startEvent id="handler_start"{flag}><signalEventDefinition signalRef="notice" /></startEvent>'
        + _flow("handler_start", "side") + '<userTask id="side" />'
        + _flow("side", "handler_end") + '<endEvent id="handler_end" /></subProcess>'
    )
    if nested:
        body = (
            '<startEvent id="outer_start" />' + _flow("outer_start", "outer_split")
            + '<parallelGateway id="outer_split" />' + _flow("outer_split", "scope")
            + '<subProcess id="scope">' + body + '</subProcess>'
            + _flow("scope", "after_scope") + '<userTask id="after_scope" />'
            + _flow("after_scope", "outer_end") + '<endEvent id="outer_end" />'
            + _flow("outer_split", "outside") + '<userTask id="outside" />'
            + _flow("outside", "outside_throw")
            + '<intermediateThrowEvent id="outside_throw"><signalEventDefinition signalRef="notice" />'
            + '</intermediateThrowEvent>' + _flow("outside_throw", "outside_end")
            + '<endEvent id="outside_end" />'
        )
    return (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:signals">'
        '<signal id="notice" name="Notice" /><process id="signal_process" isExecutable="true">'
        + body + '</process></definitions>'
    )


@dataclass(frozen=True)
class SignalRuntime:
    tenant_id: str
    user_id: int
    instance_id: int
    interrupting: bool
    nested: bool

    def pending(self) -> dict[int, str]:
        with tenant_session(self.tenant_id) as session:
            return {
                task.id: task.task_name.removesuffix(" [child]")
                for task in workflow.list_pending_tasks(session, tenant_id=self.tenant_id, user_id=self.user_id)
                if task.process_instance_id == self.instance_id
            }

    def task_id(self, name: str) -> int:
        return next(task_id for task_id, task_name in self.pending().items() if task_name == name)

    def complete(self, task_id: int) -> None:
        with tenant_session(self.tenant_id) as session:
            workflow.claim(session, tenant_id=self.tenant_id, user_id=self.user_id, work_item_id=task_id)
        with tenant_session(self.tenant_id) as session:
            workflow.complete(session, tenant_id=self.tenant_id, user_id=self.user_id, work_item_id=task_id)

    def status(self) -> str:
        with tenant_session(self.tenant_id) as session:
            return session.get(ProcessInstanceModel, self.instance_id).status

    def assert_cancelled(self, task_id: int) -> None:
        with tenant_session(self.tenant_id) as session:
            work_item = session.get(WorkItemModel, task_id)
            assert work_item.task_status == "CANCELLED"
            task = session.scalar(select(TaskModel).where(
                TaskModel.m8f_tenant_id == self.tenant_id,
                TaskModel.process_instance_id == self.instance_id,
                TaskModel.guid == work_item.task_guid,
            ))
            assert task.state == "CANCELLED"


def start_handler(
    interrupting: str | None, *, nested: bool = False, legacy: bool = False, named_start: bool = False,
) -> SignalRuntime:
    tenant_id = new_tenant_id("signal-handler")
    xml = signal_model(interrupting, nested=nested)
    if named_start:
        xml = xml.replace('<startEvent id="handler_start"', '<startEvent id="handler_start" name="Notice"')
        xml = xml.replace(
            '<signalEventDefinition signalRef="notice" /></startEvent>',
            '<signalEventDefinition /></startEvent>',
        )
    with tenant_session(tenant_id) as session:
        editor = provision_member(session, tenant_id=tenant_id, role="editor")
        user_id = editor.id
        if legacy:
            catalog.save(session, tenant_id=tenant_id, user_id=user_id, path=MODEL, xml=xml)
        else:
            model = versioned.create(
                session, tenant_id, MODEL, name="Signal handlers", files={"signals.bpmn": xml.encode()},
            )
            versioned.publish(session, model, user_id=user_id, username=editor.username)
            assert model.status == "published"
            assert model.latest_version == 1
    with tenant_session(tenant_id) as session:
        instance = workflow.start(session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=MODEL)
        instance_id = instance.id
        assert instance.bpmn_process_definition.source_bpmn_xml == xml
    return SignalRuntime(tenant_id, user_id, instance_id, interrupting != "false", nested)


def exercise_handler_lifecycle(
    runtime: SignalRuntime, *, inbox: Callable[[], dict[int, str]] | None = None,
) -> None:
    """Persist each transition; exercise overlapping and rearmed handler tasks."""
    outside = {"outside": 1} if runtime.nested else {}

    def check(expected: dict[str, int]) -> None:
        pending = runtime.pending()
        assert Counter(pending.values()) == {**expected, **outside}
        assert runtime.status() == "user_input_required"
        if inbox is not None:
            assert inbox() == pending

    check({"main": 1, "emit1": 1})
    main_id = runtime.task_id("main")
    runtime.complete(runtime.task_id("emit1"))
    if runtime.interrupting:
        check({"side": 1})
        runtime.assert_cancelled(main_id)
        side_id = runtime.task_id("side")
        if runtime.nested:
            # An outside branch can still throw while the interrupting handler
            # is running, but its consumed start must not create another task.
            runtime.complete(runtime.task_id("outside"))
            outside = {}
            check({"side": 1})
            assert runtime.task_id("side") == side_id
        runtime.complete(side_id)
    else:
        check({"main": 1, "emit2": 1, "side": 1})
        first = runtime.task_id("side")
        runtime.complete(runtime.task_id("emit2"))
        check({"main": 1, "emit3": 1, "side": 2})
        second = next(task_id for task_id, name in runtime.pending().items() if name == "side" and task_id != first)
        runtime.complete(first)
        check({"main": 1, "emit3": 1, "side": 1})
        runtime.complete(second)
        check({"main": 1, "emit3": 1})
        runtime.complete(runtime.task_id("emit3"))
        check({"main": 1, "side": 1})
        third = runtime.task_id("side")
        assert len({first, second, third}) == 3
        runtime.complete(third)
        check({"main": 1})
        runtime.complete(main_id)
    if runtime.nested:
        check({"after_scope": 1})
        runtime.complete(runtime.task_id("after_scope"))
        if outside:
            check({})
            runtime.complete(runtime.task_id("outside"))
    assert runtime.pending() == {}
    assert runtime.status() == "complete"
    if inbox is not None:
        assert inbox() == {}
