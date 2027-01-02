# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Process models that call decisions of the tenant DMN library."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from m8flow_core.models.process_instance import ProcessInstanceModel
from sqlalchemy import select

from m8flow_backend import identity, workflow
from m8flow_backend.catalog import decisions, dmn_library, dmn_references, versioned, versions
from m8flow_backend.errors import ApiError

TENANT = "tenant-library"
LATEST = "library:discounts:discount@latest"
FIXED = "library:discounts:discount@1"
PLAIN_START = '<bpmn:startEvent id="start"/>'


def table(decision_id: str, value: str, output: str) -> str:
    return (
        f'<decision id="{decision_id}" name="{decision_id}"><decisionTable id="T_{decision_id}">'
        f'<input id="I_{decision_id}"><inputExpression id="E_{decision_id}" typeRef="integer"><text>1</text>'
        f'</inputExpression></input><output id="O_{decision_id}" name="{output}" typeRef="string"/>'
        f'<rule id="R_{decision_id}"><inputEntry id="IE_{decision_id}"><text>1</text></inputEntry>'
        f'<outputEntry id="OE_{decision_id}"><text>"{value}"</text></outputEntry></rule></decisionTable></decision>'
    )


def dmn(value: str, output: str = "discount") -> str:
    return (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="d" name="rules" namespace="x">'
        f'{table("discount", value, output)}{table("shipping", value, "shipping")}</definitions>'
    )


def bpmn(*called: str, process_id: str = "decide", call: str | None = None, start: str = PLAIN_START,
         wait: bool = False) -> str:
    steps = ['<bpmn:manualTask id="wait"/>'] if wait else []
    steps += [
        f'<bpmn:businessRuleTask id="decide_{index}"><bpmn:extensionElements><spiffworkflow:calledDecisionId>'
        f"{text}</spiffworkflow:calledDecisionId></bpmn:extensionElements></bpmn:businessRuleTask>"
        for index, text in enumerate(called)
    ]
    if call:
        steps.append(f'<bpmn:callActivity id="call" calledElement="{call}"/>')
    ids = ["start", *(step.split('id="')[1].split('"')[0] for step in steps), "end"]
    flows = "".join(
        f'<bpmn:sequenceFlow id="f{i}" sourceRef="{a}" targetRef="{b}"/>'
        for i, (a, b) in enumerate(zip(ids, ids[1:], strict=False))
    )
    return (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="x">'
        '<bpmn:signal id="Signal_1" name="go"/>'
        f'<bpmn:process id="{process_id}" isExecutable="true">{start}{"".join(steps)}'
        f'<bpmn:endEvent id="end"/>{flows}</bpmn:process></bpmn:definitions>'
    )


class Tenant:
    def __init__(self, session, tenant_id: str = TENANT) -> None:
        from m8flow_core.services.authorization import ensure_v1_role

        self.session, self.id = session, tenant_id
        tenant = identity.ensure_tenant(session, tenant_id=tenant_id, slug=tenant_id)
        self.user = identity.ensure_user(
            session, username=f"editor-{tenant_id}", service="https://example.test/realms/m8flow",
            service_id=f"editor-{tenant_id}",
        )
        identity.ensure_membership(session, self.user, tenant)
        identity.sync_groups(
            session, user=self.user, group_identifiers=[f"{tenant_id}:editor"], tenant_id=tenant_id,
        )
        ensure_v1_role(session, tenant_id=tenant_id, role_name="admin", user_ids=(self.user.id,))
        session.commit()

    def publish_dmn(self, xml: str, key: str = "discounts") -> None:
        entry = dmn_library.get(self.session, self.id, key) if self._has(key) else None
        if entry is None:
            entry = dmn_library.create(self.session, self.id, key, display_name=key, description="", dmn_xml=xml)
        else:
            dmn_library.update(entry, dmn_xml=xml)
        dmn_library.publish(self.session, entry, username="editor")
        self.session.commit()

    def _has(self, key: str) -> bool:
        return any(row["key"] == key for row in dmn_library.summaries(self.session, self.id))

    def model(self, model_id: str, xml: str, **files: str):
        bodies = {"main.bpmn": xml, **{name.replace("_", "."): body for name, body in files.items()}}
        model = versioned.create(
            self.session, self.id, model_id, name=model_id,
            files={name: body.encode() for name, body in bodies.items()},
        )
        self.session.commit()
        return model

    def publish(self, model) -> None:
        versioned.publish(self.session, model, user_id=self.user.id, username=self.user.username)
        self.session.commit()

    def start(self, model_id: str):
        self.session.expire_all()
        instance = workflow.start(
            self.session, tenant_id=self.id, user_id=self.user.id, process_model_identifier=model_id,
        )
        self.session.commit()
        return instance

    def run_due(self, now: datetime | None = None) -> None:
        workflow.run_due(self.session, now=now or datetime.now(UTC), tenant_id=self.id)
        self.session.commit()

    def instances(self, model_id: str) -> list[ProcessInstanceModel]:
        self.session.expire_all()
        return list(self.session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == self.id,
            ProcessInstanceModel.process_model_identifier == model_id,
        ).order_by(ProcessInstanceModel.id)))


@pytest.fixture
def tenant(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    decisions.clear_cache()
    decisions.install_resolver_at_boot()
    yield Tenant(db_session)
    decisions.clear_cache()


def data(instance) -> dict:
    assert instance.status == "complete"
    return json.loads(instance.workflow_state_json)["data"]


def test_two_models_share_a_decision_and_only_republishing_moves_latest(tenant):
    tenant.publish_dmn(dmn("v1"))
    fixed = tenant.model("m/fixed", bpmn(FIXED))
    latest = tenant.model("m/latest", bpmn(LATEST, process_id="other"))
    tenant.publish(fixed)
    tenant.publish(latest)
    assert data(tenant.start("m/fixed"))["discount"] == "v1"
    assert data(tenant.start("m/latest"))["discount"] == "v1"
    assert versions.fields(tenant.session, latest)["library_update_available"] is False

    tenant.publish_dmn(dmn("v2"))

    assert data(tenant.start("m/latest"))["discount"] == "v1"  # the release keeps its copy
    assert versions.fields(tenant.session, latest)["library_update_available"] is True
    assert versions.fields(tenant.session, latest)["has_unpublished_changes"] is False
    assert versions.fields(tenant.session, fixed)["library_update_available"] is False

    # No edit to either draft: only "latest" has something new to publish.
    tenant.publish(fixed)
    tenant.publish(latest)
    assert (fixed.latest_version, latest.latest_version) == (1, 2)
    assert data(tenant.start("m/fixed"))["discount"] == "v1"
    assert data(tenant.start("m/latest"))["discount"] == "v2"
    assert versions.fields(tenant.session, latest)["library_update_available"] is False
    tenant.publish(latest)
    assert latest.latest_version == 2


def test_resuming_a_paused_model_keeps_its_saved_version(tenant):
    tenant.publish_dmn(dmn("v1"))
    model = tenant.model("m/latest", bpmn(LATEST))
    tenant.publish(model)
    actor = {"user_id": tenant.user.id, "username": "editor"}
    versioned.set_status(tenant.session, model, "paused", **actor)
    tenant.publish_dmn(dmn("v2"))
    versioned.set_status(tenant.session, model, "published", **actor)
    tenant.session.commit()
    assert model.latest_version == 1
    assert data(tenant.start("m/latest"))["discount"] == "v1"


def test_a_running_instance_keeps_the_version_it_started_with(tenant):
    tenant.publish_dmn(dmn("v1"))
    model = tenant.model("m/waits", bpmn(LATEST, wait=True))
    tenant.publish(model)
    instance_id = tenant.start("m/waits").id
    tenant.publish_dmn(dmn("v2"))
    tenant.publish(model)
    decisions.clear_cache()  # another worker continues the instance
    tenant.session.expire_all()

    actor = {"tenant_id": tenant.id, "user_id": tenant.user.id}
    task = workflow.list_pending_tasks(tenant.session, **actor)[0]
    workflow.claim(tenant.session, work_item_id=task.id, **actor)
    workflow.complete(tenant.session, work_item_id=task.id, **actor)
    tenant.session.commit()
    assert data(tenant.session.get(ProcessInstanceModel, instance_id))["discount"] == "v1"
    assert model.latest_version == 2


def test_parent_and_called_process_use_different_versions(tenant):
    tenant.publish_dmn(dmn("v1", "parent"))
    tenant.publish_dmn(dmn("v2", "child"))
    tenant.publish(tenant.model("m/child", bpmn(LATEST, process_id="child")))
    tenant.publish(tenant.model("m/parent", bpmn(FIXED, process_id="parent", call="child")))
    tenant.publish_dmn(dmn("v3", "child"))
    result = data(tenant.start("m/parent"))
    assert (result["parent"], result["child"]) == ("v1", "v2")


def test_one_process_calls_two_versions_and_a_second_decision_of_a_dmn(tenant):
    tenant.publish_dmn(dmn("v1", "first"))
    tenant.publish_dmn(dmn("v2"))
    tenant.publish(tenant.model("m/both", bpmn(FIXED, LATEST, "library:discounts:shipping@1")))
    result = data(tenant.start("m/both"))
    assert (result["first"], result["discount"], result["shipping"]) == ("v1", "v2", "v1")


def test_own_and_library_decisions_with_the_same_id_run_together(tenant):
    tenant.publish_dmn(dmn("library", "shared"))
    tenant.publish(tenant.model(
        "m/both", bpmn("discount", LATEST, "library:discounts:shipping@1"), own_dmn=dmn("own", "own"),
    ))
    result = data(tenant.start("m/both"))
    assert (result["own"], result["shared"], result["shipping"]) == ("own", "library", "library")


def test_timer_start_uses_the_saved_version(tenant):
    tenant.publish_dmn(dmn("v1"))
    timer = (
        '<bpmn:startEvent id="start"><bpmn:timerEventDefinition>'
        '<bpmn:timeDuration>"PT1H"</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:startEvent>'
    )
    tenant.publish(tenant.model("m/timer", bpmn(LATEST, start=timer)))
    tenant.publish_dmn(dmn("v2"))
    decisions.clear_cache()
    due = datetime.now(UTC) + timedelta(hours=25)
    tenant.run_due(due)  # the schedule, then the occurrence it creates
    tenant.run_due(due + timedelta(seconds=1))
    assert [data(row)["discount"] for row in tenant.instances("m/timer")] == ["v1"]


def test_signal_start_uses_the_saved_version(tenant):
    signal = '<bpmn:signalEventDefinition signalRef="Signal_1"/>'
    tenant.publish_dmn(dmn("v1"))
    tenant.publish(tenant.model(
        "m/catches", bpmn(LATEST, start=f'<bpmn:startEvent id="start">{signal}</bpmn:startEvent>'),
    ))
    tenant.publish(tenant.model("m/throws", bpmn(process_id="throws").replace(
        '<bpmn:endEvent id="end"/>', f'<bpmn:endEvent id="end">{signal}</bpmn:endEvent>',
    )))
    tenant.publish_dmn(dmn("v2"))
    decisions.clear_cache()
    tenant.start("m/throws")
    tenant.run_due()
    assert [data(row)["discount"] for row in tenant.instances("m/catches")] == ["v1"]


@pytest.mark.parametrize(("reference", "message"), [
    ("library:missing:discount@latest", "the DMN 'missing' is not in the library"),
    ("library:discounts:discount@9", "the DMN 'discounts' has no version 9"),
    ("library:discounts:gone@latest", "version 1 of the DMN 'discounts' has no decision 'gone'"),
    ("library:draft:discount@latest", "the DMN 'draft' has no published version"),
    ("library:discounts:discount", "is not a valid library decision reference"),
    ("library:discounts:discount@latest-1", "is not a valid library decision reference"),
    ("<![CDATA[library:discounts:discount@latest]]>", "unsupported form"),
])
def test_publish_names_an_unavailable_decision(tenant, reference, message):
    tenant.publish_dmn(dmn("v1"))
    dmn_library.create(tenant.session, tenant.id, "draft", display_name="d", description="", dmn_xml=dmn("x"))
    model = tenant.model("m/bad", bpmn(reference))
    with pytest.raises(ApiError) as refused:
        tenant.publish(model)
    assert (refused.value.status_code, refused.value.error_code) == (422, "invalid_process_model")
    assert message in refused.value.message
    assert model.latest_version is None


def test_another_tenants_dmn_is_not_found(tenant):
    Tenant(tenant.session, "other-library").publish_dmn(dmn("secret"))
    model = tenant.model("m/mine", bpmn(LATEST))
    with pytest.raises(ApiError, match="not in the library"):
        tenant.publish(model)


def test_restoring_a_version_brings_back_what_the_author_chose(tenant):
    tenant.publish_dmn(dmn("v1"))
    xml = bpmn(LATEST).replace(LATEST, f"\n  {LATEST}\n")
    model = tenant.model("m/latest", xml)
    tenant.publish(model)
    assert versions.draft_number(tenant.session, model) is None
    versioned.write_file(model, "main.bpmn", bpmn(FIXED).encode())
    tenant.publish(model)
    tenant.publish_dmn(dmn("v2"))

    versioned.restore(tenant.session, model, 1)

    assert versions.read_file(model.working, "main.bpmn").decode() == xml
    assert dmn_references.CONTENTS_KEY not in model.working
    tenant.publish(model)
    assert data(tenant.start("m/latest"))["discount"] == "v2"


def test_models_without_library_decisions_are_stored_as_before(tenant):
    model = tenant.model("m/own", bpmn("discount"), own_dmn=dmn("own"))
    tenant.publish(model)
    release = versions.release(tenant.session, model, 1)
    assert release.contents == model.working
    assert set(release.contents) == {"files", "primary_file_name", "primary_process_id"}


def test_latest_never_means_the_deleted_dmn_that_had_the_same_key(tenant):
    tenant.publish_dmn(dmn("deleted"))
    dmn_library.delete(tenant.session, dmn_library.get(tenant.session, tenant.id, "discounts"))
    tenant.session.commit()
    dmn_library.create(tenant.session, tenant.id, "discounts", dmn_xml=dmn("new"))
    model = tenant.model("m/uses", bpmn(LATEST))
    with pytest.raises(ApiError, match="has no published version"):
        tenant.publish(model)

    tenant.publish_dmn(dmn("new"))
    tenant.publish(model)
    assert data(tenant.start("m/uses"))["discount"] == "new"


def test_a_dmn_cannot_be_deleted_while_a_draft_or_current_release_uses_it(tenant):
    tenant.publish_dmn(dmn("v1"))
    model = tenant.model("m/uses", bpmn(LATEST))
    entry = dmn_library.get(tenant.session, tenant.id, "discounts")

    def used_by():
        rows = dmn_library.usage(tenant.session, tenant.id, entry.key)
        return [(row["process_model_id"], row["draft_versions"], row["published_versions"]) for row in rows]

    assert used_by() == [("m/uses", ["latest"], [])]
    tenant.publish(model)
    assert used_by() == [("m/uses", ["latest"], [1])]
    versioned.write_file(model, "main.bpmn", bpmn().encode())
    assert used_by() == [("m/uses", [], [1])]
    with pytest.raises(ApiError) as refused:
        dmn_library.delete(tenant.session, entry)
    assert (refused.value.status_code, refused.value.error_code) == (409, "dmn_in_use")
    assert "m/uses" in refused.value.message

    tenant.publish(model)  # only the old release still has it, in its own copy
    assert used_by() == []
    dmn_library.delete(tenant.session, entry)
    versioned.restore(tenant.session, model, 1)
    with pytest.raises(ApiError, match="not in the library"):
        tenant.publish(model)
