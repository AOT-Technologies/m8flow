# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Real-world conditional start scenarios through the designer's publish path.

Each model is created as a versioned process model, published over HTTP like
the designer does, fed facts over HTTP, by scripts, or by a connector, and
then run by the scheduler on real core, Postgres and RLS.
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import sqlalchemy as sa

from .support import new_tenant_id, provision_member, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

ROLES = ("tenant-admin", "editor", "reviewer", "submitter", "viewer")
NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:m8flow="https://m8flow.io/schema/bpmn/1.0"'
)


LANE = "Operations"
# Sources outlive their test, and the Celery tests poll every tenant in the
# shared database. A daily source never comes due again during the run.
DAILY = 86_400


def _in_lane(match: re.Match) -> str:
    """Put a process's user tasks in the Operations lane, as a real model would.

    Conditional starts run as a system user, so a user task with no lane would
    go to that user and no person could work it.
    """
    process_open, body = match.group(1), match.group(2)
    tasks = re.findall(r'<bpmn:userTask id="([^"]+)"', body)
    if not tasks:
        return match.group(0)
    refs = "".join(f"<bpmn:flowNodeRef>{task}</bpmn:flowNodeRef>" for task in tasks)
    process_id = re.search(r'id="([^"]+)"', process_open).group(1)
    lanes = (
        f'<bpmn:laneSet id="Lanes_{process_id}"><bpmn:lane id="Lane_{process_id}" name="{LANE}">'
        f"{refs}</bpmn:lane></bpmn:laneSet>"
    )
    return f"{process_open}{lanes}{body}</bpmn:process>"


def definitions(body: str, name: str = "Model") -> str:
    body = re.sub(r'(<bpmn:process [^>]*>)(.*?)</bpmn:process>', _in_lane, body, flags=re.S)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><bpmn:definitions {NS} id="Defs_{name}" '
        f'targetNamespace="https://example.test/{name}">{body}</bpmn:definitions>'
    )


def condition_start(start_id: str, expression: str, options: str = "", extra: str = "") -> str:
    extension = (
        f"<bpmn:extensionElements><m8flow:conditionalStart {options} /></bpmn:extensionElements>"
        if options else ""
    )
    return (
        f'<bpmn:startEvent id="{start_id}">{extension}{extra}<bpmn:conditionalEventDefinition>'
        f'<bpmn:condition xsi:type="bpmn:tFormalExpression">{expression}</bpmn:condition>'
        "</bpmn:conditionalEventDefinition></bpmn:startEvent>"
    )


def flow(flow_id: str, source: str, target: str, condition: str | None = None) -> str:
    body = (
        f'<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">{condition}</bpmn:conditionExpression>'
        if condition else ""
    )
    return f'<bpmn:sequenceFlow id="{flow_id}" sourceRef="{source}" targetRef="{target}">{body}</bpmn:sequenceFlow>'


def simple(process_id: str, start: str, start_id: str, task: str, extra_starts: str = "") -> str:
    """Start(s) -> one user task -> end."""
    extra_flows = "".join(
        flow(f"F_{sid}", sid, task)
        for sid in ("Start_manual",) if f'id="{sid}"' in extra_starts
    )
    return definitions(
        f'<bpmn:process id="{process_id}" isExecutable="true">{start}{extra_starts}'
        f'<bpmn:userTask id="{task}" name="{task}" /><bpmn:endEvent id="Done" />'
        f"{flow('F_start', start_id, task)}{extra_flows}{flow('F_end', task, 'Done')}</bpmn:process>",
        process_id,
    )


# Inventory: one instance per SKU when stock drops below its reorder level.
# Inside, a gateway picks the path from the stock level the start saw.
RESTOCK = definitions(
    '<bpmn:process id="Restock" isExecutable="true">'
    + condition_start("StockLow", "stock_level &lt; reorder_level", 'key="sku" singleActive="true"')
    + '<bpmn:exclusiveGateway id="HowLow" default="F_po" />'
    '<bpmn:userTask id="Expedite" name="Expedite supplier" />'
    '<bpmn:userTask id="RaisePO" name="Raise purchase order" />'
    '<bpmn:endEvent id="Done" />'
    + flow("F_start", "StockLow", "HowLow")
    + flow("F_expedite", "HowLow", "Expedite", "stock_level &lt; 10")
    + flow("F_po", "HowLow", "RaisePO")
    + flow("F_e_end", "Expedite", "Done")
    + flow("F_p_end", "RaisePO", "Done")
    + "</bpmn:process>",
    "Restock",
)

# Finance: no key; two facts that must be read together.
OVERDRAFT = simple(
    "Overdraft", condition_start("Overdrawn", "balance &lt; 0 and not overdraft_approved"),
    "Overdrawn", "ContactCustomer",
)

# Operations: only when CPU stays high for five minutes, per server.
CPU = simple(
    "CpuIncident", condition_start("CpuHot", "cpu_percent &gt; 90", 'key="server" holdFor="PT5M"'),
    "CpuHot", "Investigate",
)

# Sales: a manual order whose script lowers stock for the restock model.
ORDERS = definitions(
    '<bpmn:process id="Orders" isExecutable="true"><bpmn:startEvent id="Start_order" />'
    '<bpmn:scriptTask id="Ship"><bpmn:script>'
    'set_fact("inventory/restock", "stock_level", 4, key="B2")\n'
    'set_fact("inventory/restock", "reorder_level", 20, key="B2")'
    '</bpmn:script></bpmn:scriptTask><bpmn:endEvent id="Done" />'
    + flow("F1", "Start_order", "Ship") + flow("F2", "Ship", "Done")
    + "</bpmn:process>",
    "Orders",
)

# A model whose own script flips its fact back to true: a runaway chain.
ECHO = definitions(
    '<bpmn:process id="Echo" isExecutable="true">'
    + condition_start("Ping", "ping == 1")
    + '<bpmn:scriptTask id="Pong"><bpmn:script>'
    'set_fact("lab/echo", "ping", 0)\nset_fact("lab/echo", "ping", 1)'
    '</bpmn:script></bpmn:scriptTask><bpmn:endEvent id="Done" />'
    + flow("F1", "Ping", "Pong") + flow("F2", "Pong", "Done")
    + "</bpmn:process>",
    "Echo",
)

# Procurement collaboration: the retailer starts by hand, the supplier on stock.
SUPPLY = definitions(
    '<bpmn:collaboration id="Supply">'
    '<bpmn:participant id="RetailerPool" processRef="Retailer" />'
    '<bpmn:participant id="SupplierPool" processRef="Supplier" />'
    "</bpmn:collaboration>"
    '<bpmn:process id="Retailer" isExecutable="true"><bpmn:startEvent id="Start_order" />'
    '<bpmn:userTask id="PlaceOrder" name="PlaceOrder" />'
    + flow("R1", "Start_order", "PlaceOrder")
    + "</bpmn:process>"
    '<bpmn:process id="Supplier" isExecutable="true">'
    + condition_start("WarehouseLow", "warehouse_stock &lt; 100", 'key="sku"')
    + '<bpmn:userTask id="Replenish" name="Replenish" />'
    + flow("S1", "WarehouseLow", "Replenish")
    + "</bpmn:process>",
    "Supply",
)

# A daily audit that also starts as soon as a stock discrepancy appears.
AUDIT = simple(
    "Audit",
    condition_start(
        "AuditDue", "discrepancy &gt; 0", 'key="site"',
        '<bpmn:timerEventDefinition><bpmn:timeCycle xsi:type="bpmn:tFormalExpression">'
        "'R/P1D'</bpmn:timeCycle></bpmn:timerEventDefinition>",
    ),
    "AuditDue", "RunAudit",
)

# Support: agents open tickets by hand; a backlog also opens a triage.
TRIAGE = simple(
    "Triage", condition_start("Backlog", "open_tickets &gt; 100"), "Backlog", "Triage",
    extra_starts='<bpmn:startEvent id="Start_manual" />',
)


def route(model: str) -> str:
    return f"/v1.0/m8flow/process-models/{model.replace('/', ':')}"


class Lab:
    """One tenant with a user per role and an HTTP client bound to it."""

    def __init__(self, label: str):
        from m8flow_backend.app import create_app
        from m8flow_backend.auth import encode_auth_token
        from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
        from m8flow_core.models.user import UserModel

        from m8flow_backend import identity

        self.tenant = new_tenant_id(label)
        self.users = {}
        with tenant_session(self.tenant) as session:
            for role in ROLES:
                user = provision_member(session, tenant_id=self.tenant, role=role)
                self.users[role] = (user.id, encode_auth_token(user=user))
            identity.sync_lane_groups(session, user=session.get(UserModel, self.users["tenant-admin"][0]),
                                      tenant_id=self.tenant, lane_group_identifiers=[LANE])
            session.commit()
        self.client = create_app().test_client()
        self.client.cookies.set(SELECTED_TENANT_COOKIE_NAME, self.tenant)

    def headers(self, role: str = "editor", **extra) -> dict:
        return {"Authorization": f"Bearer {self.users[role][1]}", **extra}

    def revision(self, model: str) -> str:
        detail = self.client.get(route(model), headers=self.headers())
        assert detail.status_code == 200, detail.text
        return f'"{detail.json()["working_revision"]}"'

    def create(self, model: str, xml: str, *, publish: bool = True):
        from m8flow_backend.catalog import versioned

        leaf = model.rsplit("/", 1)[-1]
        with tenant_session(self.tenant) as session:
            versioned.create(session, self.tenant, model, name=leaf, files={f"{leaf}.bpmn": xml.encode()},
                             primary=f"{leaf}.bpmn")
        return self.publish(model) if publish else None

    def publish(self, model: str):
        return self.client.post(f"{route(model)}/publish", headers=self.headers(**{"If-Match": self.revision(model)}))

    def edit(self, model: str, xml: str):
        leaf = model.rsplit("/", 1)[-1]
        saved = self.client.put(
            f"{route(model)}/files/{leaf}.bpmn", data=xml.encode(),
            headers=self.headers(**{"If-Match": self.revision(model), "Content-Type": "application/octet-stream"}),
        )
        assert saved.status_code == 200, saved.text

    def status(self, model: str, status: str):
        changed = self.client.put(route(model), json={"status": status},
                                  headers=self.headers(**{"If-Match": self.revision(model)}))
        assert changed.status_code == 200, changed.text

    def write(self, model: str, facts: dict, *, key=None, role="submitter", delivery=None, expect=200):
        body = {"facts": facts, **({"key": key} if key is not None else {}),
                **({"deliveryId": delivery} if delivery else {})}
        response = self.client.post(f"{route(model)}/facts", json=body, headers=self.headers(role))
        assert response.status_code == expect, response.text
        return response.json()

    def actions(self, model: str, facts: dict, **kwargs) -> list[str]:
        return [start["action"] for start in self.write(model, facts, **kwargs)["starts"]]

    def run(self, minutes: float = 0) -> int:
        from m8flow_backend import workflow

        with tenant_session(self.tenant) as session:
            count = workflow.run_due(
                session, now=datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=2),
                tenant_id=self.tenant,
            )
            session.commit()
        return count

    def instances(self, model: str) -> list:
        from m8flow_core.models.process_instance import ProcessInstanceModel

        with tenant_session(self.tenant) as session:
            rows = session.scalars(sa.select(ProcessInstanceModel).where(
                ProcessInstanceModel.process_model_identifier == model,
            ).order_by(ProcessInstanceModel.id)).all()
            return [(row.id, row.status) for row in rows]

    def tasks(self, model: str, role: str = "tenant-admin") -> list[tuple[int, str, dict]]:
        """Open work items of the model visible to ``role``, with their data."""
        from m8flow_core.models.process_instance import ProcessInstanceModel

        from m8flow_backend import workflow

        with tenant_session(self.tenant) as session:
            items = workflow.list_pending_tasks(session, tenant_id=self.tenant, user_id=self.users[role][0])
            result = []
            for item in items:
                instance = session.get(ProcessInstanceModel, item.process_instance_id)
                if instance.process_model_identifier != model:
                    continue
                data = workflow._task_data_from_workflow_state(instance, item.task_guid)
                result.append((item.id, item.task_name, data))
            return result

    def complete(self, work_item_id: int, role: str = "tenant-admin"):
        from m8flow_backend import workflow

        user_id = self.users[role][0]
        with tenant_session(self.tenant) as session:
            workflow.claim(session, tenant_id=self.tenant, work_item_id=work_item_id, user_id=user_id)
        with tenant_session(self.tenant) as session:
            workflow.complete(session, tenant_id=self.tenant, work_item_id=work_item_id, user_id=user_id,
                              task_payload={})

    def starts(self, model: str, role: str = "viewer") -> list:
        response = self.client.get(f"{route(model)}/conditional-starts", headers=self.headers(role))
        assert response.status_code == 200, response.text
        return response.json()


def _visible(data: dict) -> dict:
    return {key: value for key, value in data.items() if not key.startswith("_")}


# ---------------------------------------------------------------------------
# Inventory


def test_inventory_restock_per_sku_with_gateway_paths_and_single_active():
    lab = Lab("restock")
    model = "inventory/restock"
    assert lab.create(model, RESTOCK).status_code == 200

    # Healthy stock does nothing; a fall below the reorder level starts one instance.
    assert lab.actions(model, {"stock_level": 80, "reorder_level": 20}, key="A1") == ["none"]
    assert lab.actions(model, {"stock_level": 15}, key="A1") == ["queued"]
    # Still low: no second instance for the same drop.
    assert lab.actions(model, {"stock_level": 12}, key="A1") == ["none"]
    # A critical drop on another SKU takes the expedite path.
    assert lab.actions(model, {"stock_level": 3, "reorder_level": 20}, key="C3") == ["queued"]
    assert lab.run() == 2

    tasks = sorted((name, _visible(data)) for _id, name, data in lab.tasks(model))
    assert tasks == [
        ("Expedite", {"sku": "C3", "stock_level": 3, "reorder_level": 20}),
        ("RaisePO", {"sku": "A1", "stock_level": 15, "reorder_level": 20}),
    ]

    # Restocked, then low again while the purchase order is still open: skipped.
    assert lab.actions(model, {"stock_level": 90}, key="A1") == ["rearmed"]
    assert lab.actions(model, {"stock_level": 5}, key="A1") == ["skipped_active"]
    # Close the open purchase order; the next drop starts again.
    [po] = [item for item in lab.tasks(model) if item[1] == "RaisePO"]
    lab.complete(po[0])
    assert lab.actions(model, {"stock_level": 90}, key="A1") == ["rearmed"]
    assert lab.actions(model, {"stock_level": 8}, key="A1") == ["queued"]
    lab.run()
    a1 = [(name, _visible(data)["stock_level"]) for _id, name, data in lab.tasks(model)
          if _visible(data).get("sku") == "A1"]
    assert a1 == [("Expedite", 8)]

    [start] = lab.starts(model)
    assert {row["key"]: row["lastResult"] for row in start["keys"]} == {"A1": True, "C3": True}

    log = lab.client.get(f"{route(model)}/facts/log?key=A1&limit=3", headers=lab.headers("viewer")).json()
    assert [row["changes"] for row in log][0] == {"stock_level": {"old": 90, "new": 8}}
    assert len(log) == 3


def test_a_workflow_writes_stock_facts_that_start_the_restock():
    lab = Lab("orders")
    lab.create("inventory/restock", RESTOCK)
    lab.create("sales/orders", ORDERS)

    started = lab.client.post(f"{route('sales/orders')}/start", headers=lab.headers("submitter"))
    assert started.status_code == 201, started.text
    lab.run()

    [(_id, name, data)] = lab.tasks("inventory/restock")
    assert (name, _visible(data)) == ("Expedite", {"sku": "B2", "stock_level": 4, "reorder_level": 20})
    log = lab.client.get(f"{route('inventory/restock')}/facts/log", headers=lab.headers("viewer")).json()
    assert {row["source"] for row in log} == {"workflow"}


def test_a_runaway_chain_of_starts_stops_at_the_loop_limit():
    lab = Lab("echo")
    model = "lab/echo"
    lab.create(model, ECHO)
    assert lab.actions(model, {"ping": 1}) == ["queued"]
    for _ in range(15):
        if not lab.run():
            break
    assert len(lab.instances(model)) == 10
    log = lab.client.get(f"{route(model)}/facts/log?limit=500", headers=lab.headers("viewer")).json()
    assert "refused_loop" in {start["action"] for row in log for start in row["starts"]}
    [start] = lab.starts(model)
    assert "loop" in start["keys"][0]["lastError"]


# ---------------------------------------------------------------------------
# Finance and operations


def test_overdraft_reads_facts_together_and_reports_bad_values():
    lab = Lab("overdraft")
    model = "finance/overdraft"
    lab.create(model, OVERDRAFT)

    assert lab.actions(model, {"balance": -50}) == ["waiting_for_facts"]
    assert lab.actions(model, {"overdraft_approved": True}) == ["none"]
    # Approval withdrawn and balance still negative in one write: one start.
    assert lab.actions(model, {"balance": -80, "overdraft_approved": False}) == ["queued"]
    # A malformed value from the core banking feed is recorded, not fatal.
    assert lab.actions(model, {"balance": "n/a"}) == ["error"]
    [start] = lab.starts(model)
    assert "TypeError" in start["keys"][0]["lastError"]
    assert lab.actions(model, {"balance": 10}) == ["rearmed"]
    lab.run()
    assert [name for _id, name, _data in lab.tasks(model)] == ["ContactCustomer"]
    # Keyed writes are refused for a keyless model.
    lab.write(model, {"balance": -1}, key="ACC-1", expect=400)


def test_cpu_incident_waits_for_the_hold_time_per_server():
    lab = Lab("cpu")
    model = "ops/cpu-incident"
    lab.create(model, CPU)

    # A short spike on web-1 clears before five minutes: nothing starts.
    assert lab.actions(model, {"cpu_percent": 97}, key="web-1") == ["held"]
    lab.run(minutes=2)
    assert lab.actions(model, {"cpu_percent": 40}, key="web-1") == ["rearmed"]
    # db-1 stays hot.
    assert lab.actions(model, {"cpu_percent": 95}, key="db-1") == ["held"]
    lab.run(minutes=3)
    assert lab.instances(model) == []
    lab.run(minutes=6)
    lab.run(minutes=6)
    [(_id, name, data)] = lab.tasks(model)
    assert (name, _visible(data)) == ("Investigate", {"server": "db-1", "cpu_percent": 95})


# ---------------------------------------------------------------------------
# Start shapes


def test_collaboration_supplier_pool_starts_on_warehouse_stock():
    lab = Lab("supply")
    model = "procurement/supply"
    assert lab.create(model, SUPPLY).status_code == 200
    lab.write(model, {"warehouse_stock": 40}, key="SKU-9")
    lab.run()
    assert [(name, _visible(data)) for _id, name, data in lab.tasks(model)] == [
        ("Replenish", {"sku": "SKU-9", "warehouse_stock": 40}),
    ]
    # The retailer pool still starts by hand.
    started = lab.client.post(f"{route(model)}/start", json={"bpmn_process_id": "Retailer"},
                              headers=lab.headers("submitter"))
    assert started.status_code == 201, started.text


def test_audit_multiple_start_fires_on_discrepancy():
    lab = Lab("audit")
    model = "inventory/audit"
    assert lab.create(model, AUDIT).status_code == 200
    assert lab.actions(model, {"discrepancy": 3}, key="warehouse-north") == ["queued"]
    lab.run()
    assert [(name, _visible(data)) for _id, name, data in lab.tasks(model)] == [
        ("RunAudit", {"site": "warehouse-north", "discrepancy": 3}),
    ]


def test_conditional_only_manual_start_needs_variables_that_meet_the_condition():
    lab = Lab("triage")
    lab.create("support/triage", TRIAGE)
    manual = lab.client.post(f"{route('support/triage')}/start", headers=lab.headers("submitter"))
    assert manual.status_code == 201, manual.text
    assert lab.actions("support/triage", {"open_tickets": 150}) == ["queued"]
    lab.run()
    assert len(lab.instances("support/triage")) == 2

    lab.create("finance/overdraft", OVERDRAFT)
    start = f"{route('finance/overdraft')}/start"
    for body in (None, {"variables": {"balance": 10, "overdraft_approved": False}}):
        refused = lab.client.post(start, json=body, headers=lab.headers("submitter"))
        assert refused.status_code == 422, refused.text
        assert "condition" in refused.json()["message"].lower()
    assert lab.instances("finance/overdraft") == []
    met = lab.client.post(start, json={"variables": {"balance": -5, "overdraft_approved": False}},
                          headers=lab.headers("submitter"))
    assert met.status_code == 201, met.text


# ---------------------------------------------------------------------------
# Publish lifecycle


def test_lifecycle_draft_publish_pause_resume_and_new_version():
    lab = Lab("lifecycle")
    model = "inventory/restock"
    lab.create(model, RESTOCK, publish=False)

    # Facts arrive while the model is still a draft: stored, nothing starts.
    assert lab.actions(model, {"stock_level": 5, "reorder_level": 20}, key="A1") == []
    lab.write(model, {"stock_level": 90, "reorder_level": 20}, key="B2")
    assert lab.starts(model) == []

    # Publishing starts every key that is already low, once.
    assert lab.publish(model).status_code == 200
    lab.run()
    assert [_visible(data)["sku"] for _id, _name, data in lab.tasks(model)] == ["A1"]

    # Paused: a new drop is remembered but starts nothing, and queued starts are dropped.
    lab.status(model, "paused")
    assert lab.actions(model, {"stock_level": 7}, key="B2") == []
    assert lab.run() == 0
    # Resumed: the drop that happened while paused starts now.
    lab.status(model, "published")
    lab.run()
    assert sorted(_visible(data)["sku"] for _id, _name, data in lab.tasks(model)) == ["A1", "B2"]

    # A new version with a different threshold keeps the memory: no duplicates.
    lab.edit(model, RESTOCK.replace("stock_level &lt; reorder_level", "stock_level &lt; reorder_level + 5"))
    assert lab.publish(model).status_code == 200
    lab.run()
    assert len(lab.tasks(model)) == 2
    [start] = lab.starts(model)
    assert start["condition"] == "stock_level < reorder_level + 5"
    # C3 sits between the old and new thresholds: only the new version starts it.
    assert lab.actions(model, {"stock_level": 22, "reorder_level": 20}, key="C3") == ["queued"]
    lab.run()
    assert sorted(_visible(data)["sku"] for _id, _name, data in lab.tasks(model)) == ["A1", "B2", "C3"]


def test_pausing_drops_a_queued_start_before_the_scheduler_runs():
    lab = Lab("unpublish")
    model = "finance/overdraft"
    lab.create(model, OVERDRAFT)
    assert lab.actions(model, {"balance": -5, "overdraft_approved": False}) == ["queued"]
    lab.status(model, "paused")
    lab.run()
    assert lab.instances(model) == []


def test_a_queued_start_survives_a_restart_and_deleting_drops_one():
    lab = Lab("restart")
    # Queued in one request; the scheduler later runs it in fresh sessions, twice.
    model = "finance/overdraft"
    lab.create(model, OVERDRAFT)
    assert lab.actions(model, {"balance": -5, "overdraft_approved": False}) == ["queued"]
    assert lab.run() == 1
    assert lab.run() == 0
    assert len(lab.instances(model)) == 1

    # Deleting a model drops its queued start.
    model = "support/triage"
    lab.create(model, TRIAGE)
    assert lab.actions(model, {"open_tickets": 150}) == ["queued"]
    deleted = lab.client.delete(route(model), headers=lab.headers("tenant-admin"))
    assert deleted.status_code == 200, deleted.text
    assert lab.run() == 0
    assert lab.instances(model) == []


def test_deleting_a_model_forgets_its_facts_sources_and_start_memory():
    from m8flow_core.models.scheduler_job import SchedulerJobModel

    lab = Lab("forget")
    model, other = "finance/overdraft", "finance/other"
    overdrawn = {"balance": -5, "overdraft_approved": False}
    source = {"connector": "bank/Balance", "valuePath": "balance", "intervalSeconds": DAILY}

    def polls() -> int:
        with tenant_session(lab.tenant) as session:
            return len(session.scalars(sa.select(SchedulerJobModel).where(
                SchedulerJobModel.job_type == "fact_source_poll",
            )).all())

    def read(name: str, path: str) -> list:
        return lab.client.get(f"{route(name)}/{path}", headers=lab.headers("viewer")).json()

    for name in (model, other):
        lab.create(name, OVERDRAFT)
        assert lab.actions(name, overdrawn, delivery="bank-1") == ["queued"]
        saved = lab.client.put(f"{route(name)}/fact-sources/balance", json=source, headers=lab.headers("editor"))
        assert saved.status_code == 200, saved.text
    assert polls() == 2

    deleted = lab.client.delete(route(model), headers=lab.headers("tenant-admin"))
    assert deleted.status_code == 200, deleted.text
    assert polls() == 1

    # A new model at the same path starts clean: the old facts start nothing.
    lab.create(model, OVERDRAFT)
    assert read(model, "facts") == []
    assert read(model, "fact-sources") == []
    assert lab.starts(model)[0]["keys"] == []
    # Nor do the old start memory or delivery id hold back its first start.
    assert lab.actions(model, overdrawn, delivery="bank-1") == ["queued"]
    assert lab.run() == 2
    assert len(lab.instances(model)) == 1

    # The other model kept its facts, source and queued start.
    assert len(read(other, "facts")) == 2
    assert len(read(other, "fact-sources")) == 1
    assert len(lab.instances(other)) == 1


@pytest.mark.parametrize(("expression", "options", "message"), [
    ("stock_level &lt;", "", "invalid condition"),
    ("len([1, 2]) &gt; 1", "", "reads no facts"),
    ("stock_level &lt; 5", 'key="not valid"', "key"),
    ("stock_level &lt; 5", 'holdFor="soon"', "holdFor"),
    ("stock_level &lt; 5", 'singleActive="maybe"', "singleActive"),
])
def test_publishing_a_broken_conditional_start_is_refused(expression, options, message):
    lab = Lab("broken")
    model = "lab/broken"
    lab.create(model, simple("Broken", condition_start("Watch", "stock_level &lt; 5"), "Watch", "Work"),
               publish=False)
    # A draft saves; the condition is checked when the model is published.
    lab.edit(model, simple("Broken", condition_start("Watch", expression, options), "Watch", "Work"))
    response = lab.publish(model)
    assert response.status_code in (400, 422), response.text
    assert message in response.json()["message"]


def test_publishing_a_conditional_start_with_a_call_activity_is_refused():
    lab = Lab("calls")
    model = "lab/parent"
    # A draft saves; the scheduler could never start the published version.
    lab.create(model, definitions(
        '<bpmn:process id="Parent" isExecutable="true">' + condition_start("Watch", "stock_level &lt; 5")
        + '<bpmn:callActivity id="Call" calledElement="Kid" /><bpmn:endEvent id="Done" />'
        + flow("F1", "Watch", "Call") + flow("F2", "Call", "Done") + "</bpmn:process>",
        "Parent",
    ), publish=False)
    response = lab.publish(model)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "unsupported_bpmn"
    assert "Call Activity 'Call'" in response.json()["message"]
    assert lab.starts(model) == []


def test_every_bpmn_file_of_a_release_watches_its_conditional_starts():
    from m8flow_backend.catalog import versioned

    lab = Lab("files")
    model = "inventory/restock"
    audit = simple("Audit", condition_start("Watch", "stock_level &lt; 5", 'key="sku"'), "Watch", "Count")
    with tenant_session(lab.tenant) as session:
        versioned.create(session, lab.tenant, model, name="restock", primary="restock.bpmn",
                         files={"restock.bpmn": RESTOCK.encode(), "audit.bpmn": audit.encode()})
    assert lab.publish(model).status_code == 200
    assert sorted(start["bpmnProcessId"] for start in lab.starts(model)) == ["Audit", "Restock"]

    # Below both thresholds: the primary file and the second file each start one.
    assert sorted(lab.actions(model, {"stock_level": 3, "reorder_level": 20}, key="A1")) == ["queued", "queued"]
    assert lab.run() == 2
    assert sorted(name for _id, name, _data in lab.tasks(model)) == ["Count", "Expedite"]


# ---------------------------------------------------------------------------
# Pulled facts


def test_a_fact_source_pulls_stock_through_the_connector_proxy(monkeypatch):
    erp = {"items": [{"sku": "A1", "qty": 6}, {"sku": "D4", "qty": 70}]}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._send([{"id": "erp/StockLevels", "parameters": []}])

        def do_POST(self):  # noqa: N802
            calls.append(self.path)
            self._send({"command_response": {"body": erp, "mimetype": "application/json", "http_status": 200},
                        "error": None, "command_response_version": 2})

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("M8FLOW_BACKEND_CONNECTOR_PROXY_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.delenv("SPIFFWORKFLOW_BACKEND_CONNECTOR_PROXY_URL", raising=False)
    try:
        lab = Lab("pull")
        model = "inventory/restock"
        lab.create(model, RESTOCK)
        for sku in ("A1", "D4"):
            lab.write(model, {"reorder_level": 20}, key=sku)
        source = lab.client.put(
            f"{route(model)}/fact-sources/stock_level", headers=lab.headers("editor"),
            json={"connector": "erp/StockLevels", "itemsPath": "items", "keyPath": "sku",
                  "valuePath": "qty", "intervalSeconds": DAILY},
        )
        assert source.status_code == 200, source.text
        lab.run(minutes=DAILY / 60 + 1)
        sources = lab.client.get(f"{route(model)}/fact-sources", headers=lab.headers("viewer")).json()
        assert calls, sources
        assert sources[0]["lastError"] is None, sources
        lab.run(minutes=DAILY / 60 + 1)
        assert [_visible(data)["sku"] for _id, _name, data in lab.tasks(model)] == ["A1"]
        facts = lab.client.get(f"{route(model)}/facts", headers=lab.headers("viewer")).json()
        assert {(row["key"], row["name"]): row["value"] for row in facts}[("D4", "stock_level")] == 70
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Delivery, concurrency, access


def test_retried_deliveries_and_concurrent_writers_start_one_instance():
    lab = Lab("concurrent")
    model = "finance/overdraft"
    lab.create(model, OVERDRAFT)
    lab.write(model, {"overdraft_approved": False})

    first = lab.write(model, {"balance": -10}, delivery="bank-1")
    retry = lab.write(model, {"balance": -99}, delivery="bank-1")
    assert retry["replayed"] and retry["starts"] == first["starts"]
    lab.write(model, {"balance": 5})

    def push(amount):
        return lab.write(model, {"balance": amount}, role="tenant-admin")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(push, [-1, -2, -3, -4, -5, -6]))
    queued = [start for result in results for start in result["starts"] if start["action"] == "queued"]
    assert len(queued) == 1, results
    lab.run()
    assert len(lab.instances(model)) == 2


@pytest.mark.parametrize(("role", "write", "read", "manage"), [
    ("tenant-admin", 200, 200, 200),
    ("editor", 200, 200, 200),
    ("reviewer", 403, 200, 403),
    ("submitter", 200, 200, 403),
    ("viewer", 403, 200, 403),
])
def test_role_access_to_fact_routes(role, write, read, manage):
    lab = Lab(f"rbac-{role}")
    model = "finance/overdraft"
    lab.create(model, OVERDRAFT)
    lab.write(model, {"balance": 1}, role=role, expect=write)
    for path in ("facts", "facts/log", "conditional-starts", "fact-sources"):
        assert lab.client.get(f"{route(model)}/{path}", headers=lab.headers(role)).status_code == read, path
    saved = lab.client.put(f"{route(model)}/fact-sources/balance", headers=lab.headers(role),
                           json={"connector": "bank/Balance", "valuePath": "balance", "intervalSeconds": 600,
                                 "enabled": False})
    assert saved.status_code == manage, saved.text


def test_tenants_cannot_see_or_feed_each_other():
    north, south = Lab("north"), Lab("south")
    model = "finance/overdraft"
    north.create(model, OVERDRAFT)
    south.create(model, OVERDRAFT)
    north.write(model, {"balance": -1, "overdraft_approved": False})
    north.run()
    south.run()
    assert len(north.instances(model)) == 1
    assert south.instances(model) == []
    assert south.client.get(f"{route(model)}/facts", headers=south.headers("viewer")).json() == []
    # A token from one tenant with the other tenant's cookie is refused.
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    south.client.cookies.set(SELECTED_TENANT_COOKIE_NAME, north.tenant)
    for response in (
        south.client.get(f"{route(model)}/facts", headers=south.headers("viewer")),
        south.client.post(f"{route(model)}/facts", json={"facts": {"balance": -5}},
                          headers=south.headers("submitter")),
    ):
        assert response.status_code == 400
        assert response.json()["error_code"] == "tenant_override_forbidden"
    assert len(north.instances(model)) == 1
