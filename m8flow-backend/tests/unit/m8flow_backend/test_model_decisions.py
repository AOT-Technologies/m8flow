# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Several DMN files and decisions per process model (decision sources)."""

from __future__ import annotations

import pytest
from m8flow_core import api

from m8flow_backend import identity, workflow
from m8flow_backend.catalog import decisions, versioned, versions
from m8flow_backend.errors import ApiError

SPIFF = "http://spiffworkflow.org/bpmn/schema/1.0/core"
needs_core_support = pytest.mark.skipif(
    not decisions.supported(), reason="installed m8flow-core has no decision sources"
)


def _decision(decision_id: str, output: str) -> str:
    return (
        f'  <decision id="{decision_id}" name="{decision_id} name">'
        f'<decisionTable id="T_{decision_id}">'
        '<input id="I_{0}"><inputExpression id="E_{0}" typeRef="integer"><text>1</text>'
        "</inputExpression></input>".format(decision_id)
        + f'<output id="O_{decision_id}" name="{output}" typeRef="string" />'
        f'<rule id="R_{decision_id}"><inputEntry id="IE_{decision_id}"><text>1</text>'
        f'</inputEntry><outputEntry id="OE_{decision_id}"><text>"{decision_id}"</text>'
        "</outputEntry></rule></decisionTable></decision>\n"
    )


def dmn(*decisions_: tuple[str, str]) -> str:
    body = "".join(_decision(d, o) for d, o in decisions_)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" '
        f'id="Defs_{decisions_[0][0]}" name="rules" namespace="https://m8flow.example/dmn">\n'
        f"{body}</definitions>\n"
    )


def bpmn(
    *decision_ids: str, process_id: str = "decide", call: str | None = None
) -> str:
    tasks, chain = [], ["start"]
    for index, decision_id in enumerate(decision_ids):
        tasks.append(
            f'<bpmn:businessRuleTask id="decide_{index}"><bpmn:extensionElements>'
            f"<spiffworkflow:calledDecisionId>{decision_id}</spiffworkflow:calledDecisionId>"
            "</bpmn:extensionElements></bpmn:businessRuleTask>"
        )
        chain.append(f"decide_{index}")
    if call:
        tasks.append(f'<bpmn:callActivity id="call" calledElement="{call}"/>')
        chain.append("call")
    chain.append("end")
    flows = "".join(
        f'<bpmn:sequenceFlow id="f{i}" sourceRef="{a}" targetRef="{b}"/>'
        for i, (a, b) in enumerate(zip(chain, chain[1:], strict=False))
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        f'xmlns:spiffworkflow="{SPIFF}" id="D_{process_id}" '
        'targetNamespace="http://bpmn.io/schema/bpmn">'
        f'<bpmn:process id="{process_id}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f"{''.join(tasks)}"
        '<bpmn:endEvent id="end"/>'
        f"{flows}</bpmn:process></bpmn:definitions>\n"
    )


TWO_DECISIONS = bpmn("route_decision", "risk_decision")
ROUTE_DMN = dmn(("route_decision", "route"))
RISK_DMN = dmn(("risk_decision", "risk"))
BOTH_DMN = dmn(("route_decision", "route"), ("risk_decision", "risk"))


# ------------------------------------------------------------- path selector


def test_single_called_decision_stays_on_todays_path() -> None:
    files = {"a-other.dmn": dmn(("other", "x")), "route.dmn": ROUTE_DMN}
    assert decisions.model_decision_sources(files, bpmn("route_decision")) is None


def test_model_without_business_rule_tasks_stays_on_todays_path() -> None:
    assert decisions.model_decision_sources({"route.dmn": ROUTE_DMN}, bpmn()) is None


def test_model_without_dmn_files_stays_on_todays_path() -> None:
    # A Business Rule Task with no DMN file keeps the no-op engine, flag or not.
    assert decisions.model_decision_sources({}, TWO_DECISIONS) is None


@needs_core_support
def test_two_files_need_decision_sources() -> None:
    sources = decisions.model_decision_sources(
        {"route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN}, TWO_DECISIONS
    )
    assert sorted(sources) == ["risk_decision", "route_decision"]
    assert sources["risk_decision"].file_name == "risk.dmn"
    assert sources["route_decision"].file_name == "route.dmn"


@needs_core_support
def test_second_decision_of_a_file_needs_decision_sources() -> None:
    sources = decisions.model_decision_sources(
        {"rules.dmn": BOTH_DMN}, bpmn("risk_decision")
    )
    assert list(sources) == ["risk_decision"]
    assert sources["risk_decision"].file_name == "rules.dmn"


@needs_core_support
def test_first_decision_of_a_two_decision_file_needs_decision_sources() -> None:
    """SpiffWorkflow's single-DMN parser can't read a file with two decisions."""
    sources = decisions.model_decision_sources(
        {"rules.dmn": BOTH_DMN}, bpmn("route_decision")
    )
    assert list(sources) == ["route_decision"]
    assert sources["route_decision"].file_name == "rules.dmn"


@needs_core_support
def test_decision_defined_in_two_files_is_ambiguous() -> None:
    with pytest.raises(decisions.DecisionSourceError, match="more than one DMN file"):
        decisions.model_decision_sources(
            {"route.dmn": ROUTE_DMN, "rules.dmn": BOTH_DMN}, TWO_DECISIONS
        )


def test_decision_summaries_list_every_decision() -> None:
    assert decisions.decision_summaries(BOTH_DMN) == [
        {"id": "route_decision", "name": "route_decision name"},
        {"id": "risk_decision", "name": "risk_decision name"},
    ]
    assert decisions.decision_summaries("<not-xml") == []


# --------------------------------------------------------- publish and start


def _seed_actor(session, tenant_id: str = "tenant-decisions"):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = identity.ensure_tenant(session, tenant_id=tenant_id, slug=tenant_id)
    user = identity.ensure_user(
        session,
        username="editor",
        service="https://example.test/realms/m8flow",
        service_id="editor-1",
        email="editor@example.test",
    )
    identity.ensure_membership(session, user, tenant)
    identity.sync_groups(
        session,
        user=user,
        group_identifiers=[f"{tenant_id}:editor"],
        tenant_id=tenant_id,
    )
    ensure_v1_role(session, tenant_id=tenant_id, role_name="admin", user_ids=(user.id,))
    session.flush()
    return tenant, user


@pytest.fixture()
def registry():
    """Install the core resolver with an empty cache, as app and worker boot do."""
    decisions.clear_cache()
    decisions.install_resolver_at_boot()
    yield
    decisions.clear_cache()
    decisions.install_resolver_at_boot()


def _publish(session, tenant, user, model_id, files):
    model = versioned.create(
        session,
        tenant.id,
        model_id,
        name=model_id,
        files={name: body.encode() for name, body in files.items()},
    )
    versioned.publish(session, model, user_id=user.id, username=user.username)
    session.commit()
    return model


def _start(session, tenant, user, model_id):
    return workflow.start(
        session, tenant_id=tenant.id, user_id=user.id, process_model_identifier=model_id
    )


def _instance_data(instance) -> dict:
    import json

    return json.loads(instance.workflow_state_json)["data"]


@needs_core_support
@pytest.mark.parametrize(
    "files",
    [
        {"decide.bpmn": TWO_DECISIONS, "route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN},
        {"decide.bpmn": TWO_DECISIONS, "rules.dmn": BOTH_DMN},
    ],
    ids=["two-files", "one-file-two-decisions"],
)
def test_every_decision_runs(db_session, tmp_path, monkeypatch, registry, files):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish(db_session, tenant, user, "orders/decide", files)
    db_session.expire_all()  # a new request: the import-time sources are gone

    instance = _start(db_session, tenant, user, "orders/decide")

    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


def test_older_core_keeps_todays_behaviour(db_session, tmp_path, monkeypatch, registry):
    """A core without decision sources: no sources are built, none resolved."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    monkeypatch.setattr(decisions, "supported", lambda: False)
    getattr(api, "set_default_decision_source_resolver", lambda _resolver: None)(None)
    tenant, user = _seed_actor(db_session)
    _publish(
        db_session,
        tenant,
        user,
        "orders/decide",
        {"decide.bpmn": TWO_DECISIONS, "route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN},
    )
    with pytest.raises(Exception, match="No DMN Diagram available"):
        _start(db_session, tenant, user, "orders/decide")


@needs_core_support
def test_single_decision_models_stay_on_todays_path(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    seen: list = []
    original = api.ImportBpmnProcessDefinitionCommand

    def spy(**kwargs):
        seen.append(kwargs.get("decision_sources"))
        return original(**kwargs)

    monkeypatch.setattr(workflow.api, "ImportBpmnProcessDefinitionCommand", spy)
    _publish(
        db_session,
        tenant,
        user,
        "orders/single",
        {
            "decide.bpmn": bpmn("route_decision"),
            "a-other.dmn": dmn(("other", "x")),
            "route.dmn": ROUTE_DMN,
        },
    )
    assert seen == [None]
    instance = _start(db_session, tenant, user, "orders/single")
    assert instance.status == "complete"
    assert instance.bpmn_process_definition.source_dmn_xml == ROUTE_DMN


@needs_core_support
def test_publish_blocks_a_decision_defined_in_two_files(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    with pytest.raises(ApiError) as blocked:
        _publish(
            db_session,
            tenant,
            user,
            "orders/ambiguous",
            {
                "decide.bpmn": TWO_DECISIONS,
                "route.dmn": ROUTE_DMN,
                "rules.dmn": BOTH_DMN,
            },
        )
    assert (blocked.value.status_code, blocked.value.error_code) == (
        422,
        "invalid_process_model",
    )
    assert "more than one DMN file" in blocked.value.message


@needs_core_support
def test_first_decision_of_a_two_decision_file_runs(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish(
        db_session, tenant, user, "orders/first",
        {"decide.bpmn": bpmn("route_decision"), "rules.dmn": BOTH_DMN},
    )
    db_session.expire_all()

    instance = _start(db_session, tenant, user, "orders/first")

    assert instance.status == "complete"
    assert _instance_data(instance)["route"] == "route_decision"


def _disk_model(tmp_path, tenant, model_id, files):
    """A model that exists only on disk, never edited in the Designer."""
    from m8flow_backend import catalog

    model_dir = tmp_path / tenant.id / model_id
    model_dir.mkdir(parents=True)
    for name, body in files.items():
        (model_dir / name).write_text(body, encoding="utf-8")
    catalog._write_process_model_json(
        tenant.id, model_id, {"primary_file_name": "decide.bpmn", "status": "published"}
    )


@needs_core_support
@pytest.mark.parametrize(
    "files",
    [
        {"decide.bpmn": TWO_DECISIONS, "route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN},
        {"decide.bpmn": bpmn("route_decision"), "rules.dmn": BOTH_DMN},
    ],
    ids=["two-files", "first-of-two-decisions"],
)
def test_a_disk_only_model_with_several_decisions_starts(
    db_session, tmp_path, monkeypatch, registry, files
):
    from m8flow_backend.catalog import versions

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _disk_model(tmp_path, tenant, "orders/disk", files)

    instance = _start(db_session, tenant, user, "orders/disk")

    assert instance.status == "complete"
    assert _instance_data(instance)["route"] == "route_decision"
    model = versions.state(db_session, tenant.id, "orders/disk")
    assert (model.status, model.latest_version) == ("published", 1)


@needs_core_support
def test_a_disk_only_single_dmn_model_keeps_the_disk_path(
    db_session, tmp_path, monkeypatch, registry
):
    from m8flow_backend.catalog import versions

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _disk_model(
        tmp_path, tenant, "orders/disk-single",
        {"decide.bpmn": bpmn("route_decision"), "route.dmn": ROUTE_DMN},
    )

    instance = _start(db_session, tenant, user, "orders/disk-single")

    assert instance.status == "complete"
    assert versions.state(db_session, tenant.id, "orders/disk-single") is None


def test_duplicate_check_finds_a_decision_in_two_files() -> None:
    files = {"a.dmn": ROUTE_DMN, "b.dmn": dmn(("route_decision", "other"))}
    with pytest.raises(decisions.DecisionSourceError, match="more than one DMN file: a.dmn, b.dmn"):
        decisions.reject_duplicate_called_decisions(files, bpmn("route_decision"))


def test_duplicate_check_finds_a_decision_twice_in_one_file() -> None:
    files = {"rules.dmn": dmn(("route_decision", "route"), ("route_decision", "again"))}
    with pytest.raises(decisions.DecisionSourceError, match="more than once in rules.dmn"):
        decisions.reject_duplicate_called_decisions(files, bpmn("route_decision"))


def test_duplicate_check_ignores_decisions_nobody_calls() -> None:
    files = {"a.dmn": ROUTE_DMN, "b.dmn": dmn(("other", "x"), ("other", "y"))}
    decisions.reject_duplicate_called_decisions(files, bpmn("route_decision"))


SINGLE_PATH_DUPLICATES = [
    {"decide.bpmn": bpmn("route_decision"), "a.dmn": ROUTE_DMN,
     "b.dmn": dmn(("route_decision", "other"))},
    {"decide.bpmn": bpmn("route_decision"),
     "rules.dmn": dmn(("route_decision", "route"), ("route_decision", "again"))},
]


@needs_core_support
@pytest.mark.parametrize("files", SINGLE_PATH_DUPLICATES, ids=["two-files", "one-file"])
def test_publish_blocks_a_duplicate_on_todays_path(
    db_session, tmp_path, monkeypatch, registry, files
):
    """Only route_decision is called, the first decision of its file: today's
    path. Publish must still refuse to pick one of the definitions silently."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    with pytest.raises(ApiError) as blocked:
        _publish(db_session, tenant, user, "orders/duplicate", files)
    assert (blocked.value.status_code, blocked.value.error_code) == (
        422,
        "invalid_process_model",
    )
    assert "route_decision" in blocked.value.message


@needs_core_support
def test_a_release_published_before_the_duplicate_check_still_starts(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    with monkeypatch.context() as before_the_check:
        before_the_check.setattr(
            decisions, "reject_duplicate_called_decisions", lambda *_args: None
        )
        _publish(db_session, tenant, user, "orders/old", SINGLE_PATH_DUPLICATES[0])
    db_session.expire_all()

    instance = _start(db_session, tenant, user, "orders/old")

    assert instance.status == "complete"
    assert _instance_data(instance)["route"] == "route_decision"


@needs_core_support
def test_publish_blocks_a_called_decision_with_no_file(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    with pytest.raises(ApiError) as blocked:
        _publish(
            db_session,
            tenant,
            user,
            "orders/missing",
            {"decide.bpmn": TWO_DECISIONS, "route.dmn": ROUTE_DMN},
        )
    assert blocked.value.status_code == 400
    assert "risk_decision" in blocked.value.message


@needs_core_support
def test_call_activity_child_with_two_decisions(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish(
        db_session,
        tenant,
        user,
        "orders/child",
        {
            "child.bpmn": bpmn("route_decision", "risk_decision", process_id="child"),
            "route.dmn": ROUTE_DMN,
            "risk.dmn": RISK_DMN,
        },
    )
    _publish(
        db_session,
        tenant,
        user,
        "orders/parent",
        {"parent.bpmn": bpmn(call="child", process_id="parent")},
    )
    db_session.expire_all()

    instance = _start(db_session, tenant, user, "orders/parent")

    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


def _publish_ambiguous_child_before_the_check(db_session, tenant, user, monkeypatch):
    """A child release whose risk_decision is in two files, published before
    publish checked for that."""
    with monkeypatch.context() as before_the_check:
        before_the_check.setattr(
            decisions, "reject_duplicate_called_decisions", lambda *_args: None
        )
        before_the_check.setattr(decisions, "model_decision_sources", lambda *_args, **_kwargs: None)
        _publish(
            db_session, tenant, user, "orders/child",
            {
                "child.bpmn": bpmn("route_decision", "risk_decision", process_id="child"),
                "a.dmn": BOTH_DMN,
                "b.dmn": dmn(("risk_decision", "other")),
            },
        )
    _publish(
        db_session, tenant, user, "orders/parent",
        {"parent.bpmn": bpmn(call="child", process_id="parent")},
    )
    decisions.clear_cache()
    db_session.expire_all()


@needs_core_support
def test_an_ambiguous_called_process_fails_start_with_a_clear_error(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish_ambiguous_child_before_the_check(db_session, tenant, user, monkeypatch)

    with pytest.raises(ApiError) as failed:
        _start(db_session, tenant, user, "orders/parent")

    assert failed.value.status_code < 500
    assert "Called process 'child' can't run" in failed.value.message
    assert "risk_decision" in failed.value.message


@needs_core_support
def test_the_diagram_of_an_ambiguous_called_process_still_resolves(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish_ambiguous_child_before_the_check(db_session, tenant, user, monkeypatch)

    child = workflow._call_activity_resolver(db_session, definitions=True)(
        api.CallActivityContext(
            tenant_id=tenant.id,
            called_element="child",
            parent_process_instance_id=None,
            parent_process_definition_id=None,
        )
    )

    assert child.process_model_identifier == "orders/child"


def test_versioned_file_rows_list_every_decision(db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, _user = _seed_actor(db_session)
    model = versioned.create(
        db_session,
        tenant.id,
        "orders/listing",
        name="listing",
        files={"decide.bpmn": TWO_DECISIONS.encode(), "rules.dmn": BOTH_DMN.encode()},
    )
    row = versioned.file_row(model, "rules.dmn")
    assert row["decision_id"] == "route_decision"
    assert [d["id"] for d in row["decisions"]] == ["route_decision", "risk_decision"]
    assert "decisions" not in versioned.file_row(model, "decide.bpmn")


def _in_subprocess(bpmn_xml: str) -> str:
    """Move every task of ``bpmn()`` into a nested embedded subprocess."""
    body_start = bpmn_xml.index('<bpmn:startEvent id="start"/>') + len(
        '<bpmn:startEvent id="start"/>'
    )
    body_end = bpmn_xml.index('<bpmn:endEvent id="end"/>')
    tasks = bpmn_xml[body_start:body_end]
    flows = bpmn_xml[
        bpmn_xml.index("<bpmn:sequenceFlow") : bpmn_xml.index("</bpmn:process>")
    ]
    inner_flows = flows.replace('sourceRef="start"', 'sourceRef="sub_start"').replace(
        'targetRef="end"', 'targetRef="sub_end"'
    )
    sub = (
        '<bpmn:subProcess id="outer"><bpmn:startEvent id="outer_start"/>'
        '<bpmn:subProcess id="sub"><bpmn:startEvent id="sub_start"/>'
        f'{tasks}<bpmn:endEvent id="sub_end"/>{inner_flows}</bpmn:subProcess>'
        '<bpmn:endEvent id="outer_end"/>'
        '<bpmn:sequenceFlow id="o1" sourceRef="outer_start" targetRef="sub"/>'
        '<bpmn:sequenceFlow id="o2" sourceRef="sub" targetRef="outer_end"/>'
        "</bpmn:subProcess>"
    )
    return (
        bpmn_xml[:body_start]
        + sub
        + '<bpmn:endEvent id="end"/>'
        + '<bpmn:sequenceFlow id="m1" sourceRef="start" targetRef="outer"/>'
        + '<bpmn:sequenceFlow id="m2" sourceRef="outer" targetRef="end"/>'
        + bpmn_xml[bpmn_xml.index("</bpmn:process>") :]
    )


@needs_core_support
def test_decisions_inside_nested_subprocesses_publish_and_run(
    db_session, tmp_path, monkeypatch, registry
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish(
        db_session,
        tenant,
        user,
        "orders/nested",
        {
            "decide.bpmn": _in_subprocess(TWO_DECISIONS),
            "route.dmn": ROUTE_DMN,
            "risk.dmn": RISK_DMN,
        },
    )
    db_session.expire_all()

    instance = _start(db_session, tenant, user, "orders/nested")

    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


def test_business_rule_task_without_any_dmn_file_publishes_and_runs(
    db_session, tmp_path, monkeypatch, registry
):
    """No DMN file at all keeps the no-op engine, as before decision sources."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish(db_session, tenant, user, "orders/no-dmn", {"decide.bpmn": TWO_DECISIONS})

    instance = _start(db_session, tenant, user, "orders/no-dmn")

    assert instance.status == "complete"
    assert "route" not in _instance_data(instance)


@needs_core_support
def test_fixing_a_dmn_after_a_blocked_publish_publishes(
    db_session, tmp_path, monkeypatch, registry
):
    """A blocked publish is rolled back and its release number reused; the
    sources cached for the broken files must not block the fixed publish."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    broken_risk = RISK_DMN.replace('id="risk_decision"', 'id="risk_decision_v2"')
    model = versioned.create(
        db_session,
        tenant.id,
        "orders/retry",
        name="orders/retry",
        files={
            "decide.bpmn": TWO_DECISIONS.encode(),
            "route.dmn": ROUTE_DMN.encode(),
            "risk.dmn": broken_risk.encode(),
        },
    )
    db_session.commit()
    with pytest.raises(ApiError, match="risk_decision"):
        versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.rollback()

    model = versioned.for_write(db_session, tenant.id, "orders/retry")
    versioned.write_file(model, "risk.dmn", RISK_DMN.encode())
    versioned.publish(db_session, model, user_id=user.id, username=user.username)
    db_session.commit()

    instance = _start(db_session, tenant, user, "orders/retry")
    assert instance.status == "complete"
    assert _instance_data(instance)["risk"] == "risk_decision"


@needs_core_support
def test_two_dmn_files_with_a_timer_start_publish(
    db_session, tmp_path, monkeypatch, registry
):
    """Import checks timer starts on a temporary definition; it must use the
    model's decision sources, not only the selected DMN file."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    timer_start = TWO_DECISIONS.replace(
        '<bpmn:startEvent id="start"/>',
        '<bpmn:startEvent id="start"><bpmn:timerEventDefinition>'
        '<bpmn:timeCycle>"R/PT24H"</bpmn:timeCycle>'
        "</bpmn:timerEventDefinition></bpmn:startEvent>",
    )
    assert timer_start != TWO_DECISIONS
    _publish(
        db_session,
        tenant,
        user,
        "orders/timer",
        {"decide.bpmn": timer_start, "route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN},
    )


@needs_core_support
def test_resolver_is_installed_when_core_supports_it(registry) -> None:
    from m8flow_core.services.decision_sources import active_decision_source_resolver

    assert active_decision_source_resolver() is decisions.resolve_decision_sources


# ------------------------------ parent and child each use their own decisions

BOTH_FILES = {"route.dmn": ROUTE_DMN, "risk.dmn": RISK_DMN}
BOTH_IDS = ("route_decision", "risk_decision")


def _start_parent_and_child(session, tenant, user, *, parent, child):
    """Publish both models and start the parent. Each is (decision ids, DMN files)."""
    child_ids, child_files = child
    parent_ids, parent_files = parent
    _publish(
        session, tenant, user, "orders/child", {"child.bpmn": bpmn(*child_ids, process_id="child"), **child_files}
    )
    _publish(
        session,
        tenant,
        user,
        "orders/parent",
        {"parent.bpmn": bpmn(*parent_ids, process_id="parent", call="child"), **parent_files},
    )
    session.expire_all()
    return _start(session, tenant, user, "orders/parent")


@needs_core_support
@pytest.mark.parametrize(
    ("parent", "child"),
    [
        ((BOTH_IDS, BOTH_FILES), (BOTH_IDS, BOTH_FILES)),
        ((("route_decision",), {"route.dmn": ROUTE_DMN}), (BOTH_IDS, BOTH_FILES)),
        ((BOTH_IDS, BOTH_FILES), (("risk_decision",), {"risk.dmn": RISK_DMN})),
    ],
    ids=["both-several", "parent-single", "child-single"],
)
def test_parent_and_child_with_their_own_decisions_run(db_session, tmp_path, monkeypatch, registry, parent, child):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    instance = _start_parent_and_child(db_session, tenant, user, parent=parent, child=child)
    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


@needs_core_support
@pytest.mark.parametrize(
    ("parent", "child", "message"),
    [
        ((("route_decision",), {}), (BOTH_IDS, BOTH_FILES), "'route_decision'.*runtime workflow"),
        ((BOTH_IDS, BOTH_FILES), (("risk_decision",), {}), "'risk_decision'.*called process 'child'"),
    ],
    ids=["parent-without-dmn", "child-without-dmn"],
)
def test_a_process_never_borrows_the_other_ones_decision(
    db_session, tmp_path, monkeypatch, registry, parent, child, message
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    with pytest.raises(Exception, match=f"No decision source for {message}"):
        _start_parent_and_child(db_session, tenant, user, parent=parent, child=child)


def test_parent_and_child_without_any_dmn_keep_the_no_op_engine(db_session, tmp_path, monkeypatch, registry):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    instance = _start_parent_and_child(
        db_session, tenant, user, parent=(("route_decision",), {}), child=(("risk_decision",), {})
    )
    assert instance.status == "complete"
    assert not {"route", "risk"} & set(_instance_data(instance))


# ------------- parent and child that share decisions, published before sources

SHARED = [
    # The parent also calls the child's risk_decision.
    ((BOTH_IDS, {"route.dmn": ROUTE_DMN}), (("risk_decision",), {"risk.dmn": RISK_DMN})),
    # The child also calls the parent's route_decision.
    ((("route_decision",), {"route.dmn": ROUTE_DMN}), (BOTH_IDS, {"risk.dmn": RISK_DMN})),
]
SHARED_IDS = ["parent-uses-child", "child-uses-parent"]


def _publish_shared_before_sources(session, tenant, user, monkeypatch, *, parent, child):
    """Publish both models as a core without decision sources did: one parser
    for parent and child, so each could call the other's decision."""
    with monkeypatch.context() as before_sources:
        before_sources.setattr(decisions, "supported", lambda: False)
        for model_id, process_id, (ids, files), call in (
            ("orders/child", "child", child, None),
            ("orders/parent", "parent", parent, "child"),
        ):
            _publish(
                session, tenant, user, model_id,
                {f"{process_id}.bpmn": bpmn(*ids, process_id=process_id, call=call), **files},
            )
    decisions.clear_cache()
    session.expire_all()


@needs_core_support
@pytest.mark.parametrize(("parent", "child"), SHARED, ids=SHARED_IDS)
def test_shared_decisions_published_before_sources_still_start(
    db_session, tmp_path, monkeypatch, registry, parent, child
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish_shared_before_sources(db_session, tenant, user, monkeypatch, parent=parent, child=child)

    instance = _start(db_session, tenant, user, "orders/parent")

    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


@needs_core_support
@pytest.mark.parametrize(("parent", "child"), SHARED, ids=SHARED_IDS)
def test_shared_decisions_published_before_sources_resume_after_a_pause(
    db_session, tmp_path, monkeypatch, registry, parent, child
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    _publish_shared_before_sources(db_session, tenant, user, monkeypatch, parent=parent, child=child)
    for model_id in ("orders/child", "orders/parent"):
        model = versions.state(db_session, tenant.id, model_id)
        versioned.set_status(db_session, model, "paused", user_id=user.id, username=user.username)
        versioned.set_status(db_session, model, "published", user_id=user.id, username=user.username)
    db_session.commit()
    decisions.clear_cache()
    db_session.expire_all()

    instance = _start(db_session, tenant, user, "orders/parent")

    assert instance.status == "complete"
    data = _instance_data(instance)
    assert (data["route"], data["risk"]) == ("route_decision", "risk_decision")


@needs_core_support
def test_a_new_publish_must_define_a_shared_decision_itself(
    db_session, tmp_path, monkeypatch, registry
):
    """Only releases published before sources keep borrowing a decision."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant, user = _seed_actor(db_session)
    (parent_ids, parent_files), (child_ids, child_files) = SHARED[0]
    _publish(
        db_session, tenant, user, "orders/child",
        {"child.bpmn": bpmn(*child_ids, process_id="child"), **child_files},
    )
    with pytest.raises(ApiError) as blocked:
        _publish(
            db_session, tenant, user, "orders/parent",
            {"parent.bpmn": bpmn(*parent_ids, process_id="parent", call="child"), **parent_files},
        )
    assert "risk_decision" in blocked.value.message
