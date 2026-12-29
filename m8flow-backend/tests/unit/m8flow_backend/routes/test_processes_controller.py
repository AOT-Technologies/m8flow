# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups
from m8flow_backend.routes.processes_controller import process_model_identifier_from_path_param
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

VALID_BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "invoice_approval_poc.bpmn"


@pytest.mark.parametrize(("encoded", "decoded"), [
    ("finance:invoice-approval", "finance/invoice-approval"),
    ("finance%3Ainvoice-approval", "finance/invoice-approval"),
    ("finance%253Ainvoice-approval", "finance/invoice-approval"),
    ("finance%253Aapprovals%2Finvoice%25253Astep", "finance/approvals/invoice/step"),
    ("finance%3Ainvoice%25zz%2", "finance/invoice%zz%2"),
    ("finance%2G%25%3Ainvoice", "finance%2G%/invoice"),
])
def test_path_param_decodes_model_id(encoded, decoded):
    assert process_model_identifier_from_path_param(encoded) == decoded


def test_path_param_rejects_ids_beyond_decoding_limit():
    from m8flow_backend.errors import ApiError

    with pytest.raises(ApiError, match="encoded too deeply") as exc:
        process_model_identifier_from_path_param("finance%2525253Ainvoice")
    assert exc.value.error_code == "invalid_process_model"


def _login_user(
    client, db_session, *, username: str, groups: list[str], tenant_id: str, v1_role: str = "user",
    seed_permissions: bool = False,
):
    from m8flow_core.services.authorization import ensure_v1_role

    ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id))
    sync_groups(db_session, user=user, group_identifiers=groups, tenant_id=tenant_id)
    if seed_permissions:
        from m8flow_backend.identity import import_yaml

        import_yaml(db_session, tenant_id=tenant_id)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name=v1_role, user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def _get_model_file(client, headers, model_id, name, *, tenant_id=None):
    suffix = f"?tenantId={tenant_id}" if tenant_id else ""
    return client.get(
        f"/v1.0/m8flow/process-models/{model_id}/files/{name}{suffix}", headers=headers,
    )


def _stored_model(session, tenant_id, model_id):
    from m8flow_backend.models.process_model_version import ProcessModelState

    return session.get(ProcessModelState, (tenant_id, model_id), populate_existing=True)


def test_versioned_model_publishes_and_restores_saved_drafts(client, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="version-editor", groups=["t1:editor"], tenant_id="t1", seed_permissions=True,
    )
    headers = {"Authorization": f"Bearer {token}"}
    base = "/v1.0/m8flow/process-models"
    path = f"{base}/finance:version-test"
    file_path = f"{path}/files/version-test.bpmn"
    created = client.post(base, headers=headers, json={"group_id": "finance", "id": "version-test"})
    assert created.status_code == 201
    assert created.json["draft_version"] == 1
    assert client.post(f"{path}/start", headers=headers).status_code == 409

    def revision(response):
        return {**headers, "If-Match": '"' + response.json["working_revision"] + '"'}

    def start_and_check(expected_name, expected_version):
        response = client.post(f"{path}/start", headers=headers)
        assert response.status_code == 201, response.json
        instance = db_session.get(ProcessInstanceModel, response.json["id"])
        assert f'name="{expected_name}"' in instance.bpmn_process_definition.source_bpmn_xml
        assert instance.bpmn_version_control_identifier.endswith(f":{expected_version}")
        return instance

    assert client.post(f"{path}/publish", headers=headers).status_code == 428
    published = client.post(f"{path}/publish", headers=revision(created))
    assert published.status_code == 200, published.json
    assert published.json["published_version"] == 1
    assert published.json["draft_version"] is None
    first = start_and_check("Task", 1)
    xml = client.get(file_path, headers=headers).data
    saved = client.put(file_path, headers=revision(published), content_type="application/octet-stream",
                       data=xml.replace(b'name="Task"', b'name="Second"'))
    assert saved.status_code == 200, saved.json
    assert saved.json["draft_version"] == 2
    assert saved.json["has_unpublished_changes"] is True
    unchanged = client.put(file_path, headers=revision(saved), content_type="application/octet-stream",
                           data=xml.replace(b'name="Task"', b'name="Second"'))
    assert unchanged.json["working_revision"] == saved.json["working_revision"]
    assert client.put(file_path, headers=revision(published), content_type="application/octet-stream",
                      data=xml).status_code == 409
    start_and_check("Task", 1)

    paused = client.put(path, headers=revision(saved), json={"status": "paused"})
    assert paused.json["draft_version"] == 2
    assert client.post(f"{path}/start", headers=headers).status_code == 409
    resumed = client.put(path, headers=revision(paused), json={"status": "published"})
    assert resumed.json["draft_version"] == 2
    start_and_check("Task", 1)

    second = client.post(f"{path}/publish", headers=revision(resumed))
    assert second.status_code == 200, second.json
    assert second.json["published_version"] == 2
    assert client.post(f"{path}/publish", headers=revision(resumed)).status_code == 409
    instance = start_and_check("Second", 2)
    assert instance.bpmn_process_definition_id != first.bpmn_process_definition_id

    restore = {"operation": "restore", "version": 1}
    assert client.put(f"{path}/working-version", headers=headers, json=restore).status_code == 428
    assert client.put(f"{path}/working-version", headers=revision(resumed), json=restore).status_code == 409
    restored = client.put(f"{path}/working-version", headers=revision(second), json=restore)
    assert restored.status_code == 200, restored.json
    assert restored.json["draft_version"] == 3
    assert client.get(file_path, headers=headers).data == xml
    start_and_check("Second", 2)
    third = client.post(f"{path}/publish", headers=revision(restored))
    assert third.json["published_version"] == 3
    start_and_check("Task", 3)
    history = client.get(f"{path}/versions", headers=headers)
    assert history.status_code == 200, history.json
    assert [row["version"] for row in history.json["versions"]] == [3, 2, 1]
    invalid = client.put(
        file_path, headers=revision(third), content_type="application/octet-stream",
        data=b'<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"><process id="invalid"/></definitions>',
    )
    assert invalid.json["draft_version"] == 4
    failed = client.post(f"{path}/publish", headers=revision(invalid))
    assert failed.status_code == 422
    start_and_check("Task", 3)
    discarded = client.put(f"{path}/working-version", headers=revision(invalid), json={"operation": "discard"})
    assert discarded.json["draft_version"] is None
    assert client.get(file_path, headers=headers).data == xml


def test_version_history_permissions_and_tenant_scope(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    path = "/v1.0/m8flow/process-models/finance:invoice-approval"
    endpoints = {f"{path}/versions": ["GET"], f"{path}/publish": ["POST"], f"{path}/working-version": ["PUT"]}
    for role, expected in (("editor", (True, True, True)), ("viewer", (True, False, False)),
                           ("submitter", (False, False, False))):
        _, token = _login_user(
            client, db_session, username=f"version-{role}", groups=[f"t1:{role}"], tenant_id="t1",
            seed_permissions=True,
        )
        headers = {"Authorization": f"Bearer {token}"}
        result = client.post("/v1.0/permissions-check", headers=headers, json={"requests_to_check": endpoints})
        assert result.status_code == 200, result.json
        actual = tuple(result.json["results"][url][methods[0]] for url, methods in endpoints.items())
        assert actual == expected
        assert client.get(f"{path}/versions", headers=headers).status_code == (200 if expected[0] else 404)
        if not expected[1]:
            assert client.post(f"{path}/publish", headers=headers).status_code == 403
            assert client.put(f"{path}/working-version", headers=headers, json={"operation": "discard"}).status_code == 403

    _, token = _login_user(client, db_session, username="version-other", groups=["t2:editor"], tenant_id="t2")
    headers = {"Authorization": f"Bearer {token}", "If-Match": "unrelated"}
    assert client.get(f"{path}/versions?tenantId=t1", headers=headers).status_code == 404
    assert client.put(f"{path}/working-version?tenantId=t1", headers=headers,
                      json={"operation": "discard"}).status_code == 404


@pytest.mark.parametrize("replacement_generation", [None, "f" * 32], ids=["removed", "recreated"])
def test_start_rejects_stale_model_state_during_release_bootstrap(
    client, db_session, tmp_path, monkeypatch, replacement_generation,
):
    from sqlalchemy import delete, update

    from m8flow_backend.catalog import default_bpmn_xml, versions
    from m8flow_backend.models.process_model_version import ProcessModelState

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="start-editor", groups=["t1:editor"], tenant_id="t1", seed_permissions=True,
    )
    model_id = "finance/bootstrap"
    versions.initialize(
        db_session, "t1", model_id,
        versions.snapshot({"bootstrap.bpmn": default_bpmn_xml(process_id="bootstrap").encode()}),
        display_name="Bootstrap", status="published",
    )
    db_session.commit()

    lock_tenant = versions.lock_tenant

    def change_state_after_lock(session, tenant_id):
        lock_tenant(session, tenant_id)
        if replacement_generation is None:
            change = delete(ProcessModelState)
        else:
            change = update(ProcessModelState).values(generation=replacement_generation)
        session.execute(change.where(
            ProcessModelState.m8f_tenant_id == tenant_id,
            ProcessModelState.model_id == model_id,
        ).execution_options(synchronize_session=False))

    monkeypatch.setattr(versions, "lock_tenant", change_state_after_lock)
    response = client.post(
        "/v1.0/m8flow/process-models/finance:bootstrap/start",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409, response.json
    assert response.json["error_code"] == "stale_working_revision"


@pytest.mark.parametrize(("instance_create", "model_start"), [
    (True, False), (False, True), (True, True),
], ids=["instance-grant-only", "model-grant-only", "both-grants"])
def test_model_start_permission_requires_instance_and_model_grants(
    client, db_session, monkeypatch, tmp_path, instance_create, model_start,
):
    from sqlalchemy import select

    from m8flow_backend.catalog import default_bpmn_xml, versions
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.services.authorization import grant_permission_to_user

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    tenant = ensure_tenant(db_session, tenant_id="t1")
    ensure_tenant(db_session, tenant_id="t2")
    user = ensure_user(db_session, username="custom-starter", service="https://example.test/realms/m8flow",
                       service_id="custom-starter")
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=["t1:custom-starter"], tenant_id=tenant.id)
    for tenant_id, name, status in (
        ("t1", "review", "published"), ("t1", "draft", "draft"),
        ("t1", "paused", "paused"), ("t2", "other", "published"),
    ):
        versions.initialize(
            db_session, tenant_id, f"finance/{name}",
            versions.snapshot({f"{name}.bpmn": default_bpmn_xml(process_id=name).encode()}),
            display_name=name, status=status,
        )
    if instance_create:
        grant_permission_to_user(
            db_session, user_id=user.id, permission="create", command="route.create",
            resource_type="tenant", resource_id="/process-instances",
        )
    if model_start:
        for name in ("review", "draft", "paused", "other"):
            grant_permission_to_user(
                db_session, user_id=user.id, permission="start", command="process.start",
                resource_type="tenant", resource_id=f"/process-models/finance/{name}",
            )
    db_session.commit()
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant.id)
    headers = {"Authorization": f"Bearer {encode_auth_token(user=user)}"}
    base = "/v1.0/m8flow/process-models"
    hint_path = f"{base}/finance%253Areview/start"
    result = client.post(
        "/v1.0/permissions-check", headers=headers,
        json={"requests_to_check": {hint_path: ["POST"], "/v1.0/process-instances": ["POST"]}},
    )
    assert result.status_code == 200, result.json
    can_start = instance_create and model_start
    assert result.json["results"][hint_path]["POST"] is can_start
    assert result.json["results"]["/v1.0/process-instances"]["POST"] is instance_create
    response = client.post(f"{base}/finance:review/start", headers=headers)
    assert response.status_code == (201 if can_start else 403), response.json
    thin_start = client.post(
        "/v1.0/process-instances", headers=headers, json={"process_model_identifier": "finance/review"},
    )
    assert thin_start.status_code == (201 if can_start else 403), thin_start.json
    if can_start:
        for name, status in (("other", 404), ("draft", 409), ("paused", 409)):
            response = client.post(f"{base}/finance:{name}/start", headers=headers)
            assert response.status_code == status, response.json
    else:
        assert db_session.scalar(select(BpmnProcessDefinitionModel.id).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant.id,
        )) is None


def test_working_version_restore_rolls_back_if_response_preparation_fails(
    client, db_session, tmp_path, monkeypatch,
):
    from m8flow_backend.catalog import default_bpmn_xml, versioned, versions
    from m8flow_backend.helpers import response_helper

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="restore-editor", groups=["t1:editor"], tenant_id="t1", seed_permissions=True,
    )
    model_id = "finance/restore"
    original_xml = default_bpmn_xml(process_id="restore")
    published = versions.snapshot({"restore.bpmn": original_xml.encode()})
    draft = versions.snapshot({"restore.bpmn": original_xml.replace('name="Task"', 'name="Draft task"').encode()})
    model = versions.initialize(db_session, "t1", model_id, published, display_name="Restore", status="published")
    versions.replace_working(model, draft)
    revision = model.working_revision
    db_session.commit()

    def fail_response_preparation(session, model):
        assert model.working == published
        session.flush()
        raise RuntimeError("injected failure after restoring the published version")

    original_error_response = response_helper.error_response

    def check_rollback(error_code, message, status_code):
        from flask import g

        assert not g.db_session.in_transaction()
        return original_error_response(error_code, message, status_code)

    monkeypatch.setattr(versioned, "identity", fail_response_preparation)
    monkeypatch.setattr(response_helper, "error_response", check_rollback)
    response = client.put(
        "/v1.0/m8flow/process-models/finance:restore/working-version",
        headers={"Authorization": f"Bearer {token}", "If-Match": f'"{revision}"'},
        json={"operation": "restore", "version": 1},
    )
    assert response.status_code == 500, response.json
    assert response.json["error_code"] == "internal_server_error"
    model = _stored_model(db_session, "t1", model_id)
    assert model.working == draft
    assert model.working_revision == revision


def _seed_catalog(tmp_path, monkeypatch, *, tenant_id: str) -> None:
    root = tmp_path / "bpmn" / tenant_id
    model_dir = root / "finance" / "invoice-approval"
    model_dir.mkdir(parents=True)
    (root / "finance" / "process_group.json").write_text(
        json.dumps({"display_name": "Finance", "description": "Finance flows"}),
        encoding="utf-8",
    )
    (model_dir / "invoice-approval.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<process id="simple_approval"/></definitions>',
        encoding="utf-8",
    )
    (model_dir / "simple-call-child.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        '<process id="Process_simple_call_child"/></definitions>',
        encoding="utf-8",
    )
    (model_dir / "invoice-form-schema.json").write_text("{}", encoding="utf-8")
    (model_dir / "process_model.json").write_text(
        json.dumps(
            {
                "display_name": "Invoice Approval",
                "description": "Two-step",
                "primary_file_name": "invoice-approval.bpmn",
                "primary_process_id": "stale_process_id",
                # Published so the start-path tests exercise starting, not the
                # publish gate. `onboarding/new-hire` below deliberately has no
                # status, covering the draft default.
                "status": "published",
            }
        ),
        encoding="utf-8",
    )
    other = root / "onboarding" / "new-hire"
    other.mkdir(parents=True)
    (root / "onboarding" / "process_group.json").write_text(
        json.dumps({"display_name": "Onboarding"}),
        encoding="utf-8",
    )
    (other / "process_model.json").write_text(
        json.dumps({"display_name": "New Hire", "status": "draft"}),
        encoding="utf-8",
    )
    (other / "new-hire.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"/>',
        encoding="utf-8",
    )
    empty = root / "archived"
    empty.mkdir(parents=True)
    (empty / "process_group.json").write_text(
        json.dumps({"display_name": "Archived", "description": "No models yet"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))


def _seed_instance(
    db_session,
    *,
    tenant_id: str,
    initiator_id: int,
    process_model_identifier: str,
    start: int | None,
    status: str = "complete",
):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    now = int(time.time())
    terminal = status in {"complete", "error", "terminated"}
    instance = ProcessInstanceModel(
        m8f_tenant_id=tenant_id,
        process_model_identifier=process_model_identifier,
        process_model_display_name=process_model_identifier.split("/")[-1],
        process_initiator_id=initiator_id,
        status=status,
        started_at=datetime.fromtimestamp(start, UTC) if start is not None else None,
        ended_at=datetime.fromtimestamp(start + 60, UTC) if start is not None and terminal else None,
        created_at=datetime.fromtimestamp(now, UTC),
        updated_at=datetime.fromtimestamp(now, UTC),
    )
    db_session.add(instance)
    db_session.flush()
    return instance


def test_tenant_admin_lists_models_with_run_stats(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="admin-stats", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 60,
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 40 * 24 * 60 * 60,  # outside 30d window
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert len(body) == 2
    by_id = {row["id"]: row for row in body}
    invoice = by_id["finance/invoice-approval"]
    assert invoice["display_name"] == "Invoice Approval"
    assert invoice["group_id"] == "finance"
    assert invoice["group_display_name"] == "Finance"
    assert invoice["last_run_at"] == datetime.fromtimestamp(now - 60, UTC).isoformat()
    assert invoice["runs_30d"] == 1
    assert invoice["status"] == "published"
    response = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    invoice = {row["id"]: row for row in response.get_json()}["finance/invoice-approval"]
    assert invoice["bpmn_process_ids"] == ["simple_approval", "Process_simple_call_child"]
    assert invoice["bpmn_processes"] == [
        {"id": "simple_approval", "file_name": "invoice-approval.bpmn"},
        {"id": "Process_simple_call_child", "file_name": "simple-call-child.bpmn"},
    ]
    hire = by_id["onboarding/new-hire"]
    assert hire["display_name"] == "New Hire"
    assert hire["last_run_at"] is None
    assert hire["runs_30d"] == 0
    assert hire["status"] == "draft"


def test_connexion_process_model_list_grant_is_version_and_tenant_scoped(
    client, db_session, tmp_path, monkeypatch
):
    """The Connexion operation honors real tenant grants through both API versions.

    The user is a member of both tenants but only has the editor grant in t1.
    This distinguishes tenant-scoped authorization from mere membership and
    verifies V1/V2 path normalization reaches the same permission resource.
    """
    from m8flow_backend.identity import import_yaml

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    user, token = _login_user(
        client,
        db_session,
        username="versioned-connexion-editor",
        groups=["t1:editor"],
        tenant_id="t1",
        seed_permissions=True,
    )
    tenant_t2 = ensure_tenant(db_session, tenant_id="t2", slug="t2")
    ensure_membership(db_session, user, tenant_t2)
    # The tenant-qualified group establishes t2 membership, but has no grant
    # to list models in t2. Materialize t2's real permission rows as well.
    sync_groups(
        db_session,
        user=user,
        group_identifiers=["t2:unprivileged"],
        tenant_id="t2",
    )
    import_yaml(db_session, tenant_id="t2")
    db_session.commit()

    headers = {"Authorization": f"Bearer {token}"}
    results = {}
    for version_prefix in ("/v1.0", "/v2.0"):
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
        allowed = client.get(
            f"{version_prefix}/m8flow/process-models", headers=headers
        )
        assert allowed.status_code == 200, allowed.get_json()
        assert {model["tenant_id"] for model in allowed.get_json()} == {"t1"}
        assert {model["id"] for model in allowed.get_json()} == {
            "finance/invoice-approval",
            "onboarding/new-hire",
        }

        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
        denied = client.get(
            f"{version_prefix}/m8flow/process-models", headers=headers
        )
        assert denied.status_code == 200, denied.get_json()
        assert denied.get_json() == []
        results[version_prefix] = (allowed.get_json(), denied.get_json())

    assert results["/v1.0"] == results["/v2.0"]


def test_process_models_can_filter_by_process_initiator(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    owner_a, token = _login_user(
        client, db_session, username="owner-a", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    owner_b = ensure_user(
        db_session,
        username="owner-b",
        service="https://example.test/realms/m8flow",
        service_id="owner-b",
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=owner_a.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=owner_b.id,
        process_model_identifier="onboarding/new-hire",
        start=now,
    )
    db_session.commit()

    response = client.get(
        f"/v1.0/m8flow/process-models?started_by_id={owner_b.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert [row["id"] for row in response.get_json()] == ["onboarding/new-hire"]


def test_process_model_owner_filter_uses_stable_user_id_for_duplicate_usernames(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    owner_t1 = ensure_user(
        db_session,
        username="same-name",
        service="https://issuer-a.example.test",
        service_id="subject-a",
    )
    owner_t2 = ensure_user(
        db_session,
        username="same-name",
        service="https://issuer-b.example.test",
        service_id="subject-b",
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=owner_t1.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    _seed_instance(
        db_session,
        tenant_id="t2",
        initiator_id=owner_t2.id,
        process_model_identifier="finance/invoice-approval",
        start=now,
    )
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    response = client.get(
        f"/v1.0/m8flow/process-models?started_by_id={owner_t1.id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    rows = response.get_json()
    assert [(row["tenant_id"], row["id"]) for row in rows] == [
        ("t1", "finance/invoice-approval")
    ]


def test_catalog_list_does_not_include_another_tenants_files(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    other = tmp_path / "bpmn" / "t2" / "secret" / "payroll"
    other.mkdir(parents=True)
    (other / "payroll.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"/>',
        encoding="utf-8",
    )

    _user, token = _login_user(
        client, db_session, username="editor-files", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    ids = {row["id"] for row in response.get_json()}
    assert "secret/payroll" not in ids
    assert "finance/invoice-approval" in ids


def test_group_filter_and_unknown_group(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor2", groups=["t1:editor"], tenant_id="t1"
    )

    filtered = client.get(
        "/v1.0/m8flow/process-models?group=finance",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert filtered.status_code == 200
    rows = filtered.get_json()
    assert [row["id"] for row in rows] == ["finance/invoice-approval"]

    missing = client.get(
        "/v1.0/m8flow/process-models?group=does-not-exist",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 200
    assert missing.get_json() == []


def test_reviewer_gets_empty_list(client, db_session, tmp_path, monkeypatch):
    """reviewer lacks /process-models list grant (and editor fallback); [] not 403."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer", groups=["t1:reviewer"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == []


def test_super_admin_lists_models_across_tenants(client, db_session, tmp_path, monkeypatch):
    """All Tenants (no cookie, no tenantId) fans out over the registered
    tenants' catalog directories. Model identifiers are catalog paths and DO
    collide across tenants, so every row carries its own tenant_id.
    """
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="super-admin", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", name="Tenant Two", slug="t2")
    db_session.commit()
    # Drop the cookie _login_user set so All Tenants has no concrete tenant.
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    merged = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert merged.status_code == 200
    rows = merged.get_json()
    assert {row["tenant_id"] for row in rows} == {"t1", "t2"}
    # The same identifier exists in both tenants and stays two distinct rows.
    collided = [r for r in rows if r["id"] == "finance/invoice-approval"]
    assert {r["tenant_id"] for r in collided} == {"t1", "t2"}

    ok = client.get(
        "/v1.0/m8flow/process-models?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok.status_code == 200
    assert len(ok.get_json()) == 2


def test_thin_v1_process_models_unchanged(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor3", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == [
        "finance/invoice-approval",
        "onboarding/new-hire",
    ]


def test_thin_v1_save_rejects_existing_model_without_bpmn(client, db_session, tmp_path, monkeypatch):
    from m8flow_backend.catalog import default_bpmn_xml, versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="thin-editor", groups=["t1:editor"], tenant_id="t1", seed_permissions=True,
    )
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/v1.0/process-models"
    model_id = "finance/thin-save"
    xml = default_bpmn_xml(process_id="thin_save")

    created = client.post(endpoint, headers=headers, json={"path": model_id, "xml": xml})
    assert created.status_code == 201, created.json

    updated_xml = xml.replace('name="Task"', 'name="Updated task"')
    updated = client.post(endpoint, headers=headers, json={"path": model_id, "xml": updated_xml})
    assert updated.status_code == 201, updated.json
    model = _stored_model(db_session, "t1", model_id)
    assert versions.read_file(model.working, "thin-save.bpmn") == updated_xml.encode()

    invalid_snapshot = versions.snapshot({"form-schema.json": b"{}"})
    versions.replace_working(model, invalid_snapshot)
    invalid_revision = model.working_revision
    db_session.commit()

    rejected = client.post(endpoint, headers=headers, json={"path": model_id, "xml": xml})
    assert rejected.status_code == 400, rejected.json
    assert rejected.json == {
        "error_code": "invalid_process_model",
        "message": "Select a primary BPMN file.",
    }
    model = _stored_model(db_session, "t1", model_id)
    assert model.working == invalid_snapshot
    assert model.working_revision == invalid_revision


def test_editor_lists_groups_with_empty_group_and_last_run(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="editor-groups", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 120,
    )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    by_id = {row["id"]: row for row in body}
    assert set(by_id) == {"archived", "finance", "onboarding"}
    assert by_id["finance"]["display_name"] == "Finance"
    assert by_id["finance"]["description"] == "Finance flows"
    assert by_id["finance"]["model_count"] == 1
    assert by_id["finance"]["last_run_at"] == datetime.fromtimestamp(now - 120, UTC).isoformat()
    assert by_id["onboarding"]["model_count"] == 1
    assert by_id["onboarding"]["last_run_at"] is None
    assert by_id["onboarding"]["description"] == ""
    assert by_id["archived"]["display_name"] == "Archived"
    assert by_id["archived"]["model_count"] == 0
    assert by_id["archived"]["last_run_at"] is None


def test_reviewer_gets_empty_groups_list(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-groups", groups=["t1:reviewer"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == []


def test_super_admin_catalog_write_still_requires_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    """Reads relax under All Tenants; catalog writes must not -- a create has
    to land in exactly one tenant."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="super-admin-write", groups=["super-admin"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    response = client.post(
        "/v1.0/m8flow/process-groups",
        json={"id": "newgroup", "display_name": "New Group"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_required"


def test_super_admin_lists_groups_across_tenants(client, db_session, tmp_path, monkeypatch):
    """Groups fan out the same way as models under All Tenants."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="super-admin-groups", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", name="Tenant Two", slug="t2")
    db_session.commit()
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)

    merged = client.get(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert merged.status_code == 200
    assert {row["tenant_id"] for row in merged.get_json()} == {"t1", "t2"}

    ok = client.get(
        "/v1.0/m8flow/process-groups?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok.status_code == 200
    assert len(ok.get_json()) == 3


def test_tenant_admin_gets_process_model_detail(client, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.bpmn_process_definition import (
        BpmnProcessDefinitionModel,
        PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY,
    )
    from m8flow_core.models.scheduler_job import SchedulerJobModel, SchedulerJobType

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="admin-detail", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    now = int(time.time())
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 90,
        status="complete",
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 30,
        status="running",
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    schedule_times = [
        datetime(2026, 2, 3, 4, 5, tzinfo=UTC),
        datetime(2026, 2, 3, 5, 5, tzinfo=UTC),
    ]
    schedule_definitions = []
    for tenant_id, suffix in (("t1", "first"), ("t1", "second"), ("t2", "other-tenant")):
        definition = BpmnProcessDefinitionModel(
            process_xml_digest=f"timer-{tenant_id}-{suffix}",
            bpmn_identifier="finance/invoice-approval",
            properties_json={
                PROCESS_MODEL_IDENTIFIER_PROPERTY_KEY: "finance/invoice-approval",
            },
            m8f_tenant_id=tenant_id,
        )
        db_session.add(definition)
        schedule_definitions.append((tenant_id, suffix, definition))
    db_session.flush()
    for index, (tenant_id, suffix, definition) in enumerate(schedule_definitions):
        run_at = schedule_times[index] if tenant_id == "t1" else datetime(2026, 2, 3, 3, 5, tzinfo=UTC)
        db_session.add(
            SchedulerJobModel(
                job_key=f"timer-start-{tenant_id}-{suffix}",
                job_type="timer_start",
                bpmn_process_definition_id=definition.id,
                run_at=run_at,
                payload_json={},
                created_at=run_at,
                updated_at=run_at,
                m8f_tenant_id=tenant_id,
            )
        )
    # Newer core releases distinguish a one-shot timer occurrence from the
    # recurring schedule. Only create that fixture when this core version
    # supports the job type; b3 validates job types against its enum.
    occurrence_type = getattr(SchedulerJobType, "timer_start_occurrence", None)
    if occurrence_type is not None:
        occurrence_run_at = datetime(2026, 2, 3, 2, 5, tzinfo=UTC)
        db_session.add(
            SchedulerJobModel(
                job_key="timer-occurrence-t1",
                job_type=occurrence_type.value,
                bpmn_process_definition_id=schedule_definitions[0][2].id,
                run_at=occurrence_run_at,
                payload_json={},
                created_at=occurrence_run_at,
                updated_at=occurrence_run_at,
                m8f_tenant_id="t1",
            )
        )
        # The same model identifier in another tenant deliberately has both
        # kinds of timer row. Neither may leak into the t1 detail response.
        other_occurrence_run_at = datetime(2026, 2, 3, 2, 15, tzinfo=UTC)
        db_session.add(
            SchedulerJobModel(
                job_key="timer-occurrence-t2",
                job_type=occurrence_type.value,
                bpmn_process_definition_id=schedule_definitions[2][2].id,
                run_at=other_occurrence_run_at,
                payload_json={},
                created_at=other_occurrence_run_at,
                updated_at=other_occurrence_run_at,
                m8f_tenant_id="t2",
            )
        )
    db_session.commit()

    response = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["id"] == "finance/invoice-approval"
    assert body["display_name"] == "Invoice Approval"
    assert body["description"] == "Two-step"
    assert body["group_id"] == "finance"
    assert body["group_display_name"] == "Finance"
    assert body["last_run_at"] == datetime.fromtimestamp(now - 30, UTC).isoformat()
    assert body["running_now"] == 1
    assert body["runs_30d"] == 2
    assert body["timer_start_schedules"] == [
        {"next_run_at": "2026-02-03T04:05:00+00:00"},
        {"next_run_at": "2026-02-03T05:05:00+00:00"},
    ]
    assert all(
        row["next_run_at"] not in {
            "2026-02-03T03:05:00+00:00",
            "2026-02-03T02:15:00+00:00",
        }
        for row in body["timer_start_schedules"]
    )
    assert len(body["recent_instances"]) == 2
    assert body["recent_instances"][0]["status"] == "running"
    assert body["recent_instances"][0]["started_by"] == "admin-detail"
    assert body["recent_instances"][0]["duration_seconds"] is None
    assert body["recent_instances"][1]["duration_seconds"] == 60
    names = {f["name"]: f for f in body["files"]}
    assert "invoice-approval.bpmn" in names
    assert names["invoice-approval.bpmn"]["primary"] is True
    assert "invoice-form-schema.json" in names
    assert names["invoice-form-schema.json"]["primary"] is False
    assert "process_model.json" not in names


def test_detail_when_bpmn_filename_differs_from_model_id(client, db_session, tmp_path, monkeypatch):
    """Template-created models keep the template BPMN name, not {leaf-id}.bpmn."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    model_dir = tmp_path / "bpmn" / "t1" / "test-process-group" / "wfh-group-4355dd7e70"
    model_dir.mkdir(parents=True)
    (tmp_path / "bpmn" / "t1" / "test-process-group" / "process_group.json").write_text(
        json.dumps({"display_name": "Test process group"}),
        encoding="utf-8",
    )
    (model_dir / "wfh-approval.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"/>',
        encoding="utf-8",
    )
    (model_dir / "process_model.json").write_text(
        json.dumps(
            {
                "display_name": "WFH approval",
                "primary_file_name": "wfh-approval.bpmn",
            }
        ),
        encoding="utf-8",
    )
    _user, token = _login_user(
        client, db_session, username="editor-wfh", groups=["t1:editor"], tenant_id="t1"
    )

    listed = client.get(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert listed.status_code == 200
    assert "test-process-group/wfh-group-4355dd7e70" in {
        row["id"] for row in listed.get_json()
    }

    response = client.get(
        "/v1.0/m8flow/process-models/test-process-group:wfh-group-4355dd7e70",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["id"] == "test-process-group/wfh-group-4355dd7e70"
    assert body["display_name"] == "WFH approval"
    names = {f["name"]: f for f in body["files"]}
    assert names["wfh-approval.bpmn"]["primary"] is True

    encoded = client.get(
        "/v1.0/m8flow/process-models/test-process-group%3Awfh-group-4355dd7e70",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert encoded.status_code == 200
    assert encoded.get_json()["id"] == "test-process-group/wfh-group-4355dd7e70"


def test_editor_saves_bpmn_file_with_a_non_leaf_name_writes_only_the_real_file(
    client, db_session, tmp_path, monkeypatch
):
    """Regression for architecture review finding W2: catalog._model_file_path
    used to hard-code {model-id-leaf}.bpmn regardless of the file actually
    being written, so every edit to a template-created model (which keeps its
    template's original filename, e.g. wfh-approval.bpmn under model id
    wfh-group-4355dd7e70) wrote the real file *and* a phantom
    wfh-group-4355dd7e70.bpmn alongside it."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    model_dir = tmp_path / "bpmn" / "t1" / "test-process-group" / "wfh-group-4355dd7e70"
    model_dir.mkdir(parents=True)
    (tmp_path / "bpmn" / "t1" / "test-process-group" / "process_group.json").write_text(
        json.dumps({"display_name": "Test process group"}),
        encoding="utf-8",
    )
    (model_dir / "wfh-approval.bpmn").write_text(
        '<?xml version="1.0"?><definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"/>',
        encoding="utf-8",
    )
    (model_dir / "process_model.json").write_text(
        json.dumps({"display_name": "WFH approval", "primary_file_name": "wfh-approval.bpmn"}),
        encoding="utf-8",
    )
    _user, token = _login_user(
        client, db_session, username="editor-wfh-save", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    xml = VALID_BPMN.read_bytes()

    response = client.put(
        "/v1.0/m8flow/process-models/test-process-group:wfh-group-4355dd7e70/files/wfh-approval.bpmn",
        data=xml,
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 200

    saved = _get_model_file(client, {"Authorization": f"Bearer {token}"},
                            "test-process-group:wfh-group-4355dd7e70", "wfh-approval.bpmn")
    assert saved.data == xml
    assert response.get_json()["draft_version"] == 2
    phantom = model_dir / "wfh-group-4355dd7e70.bpmn"
    assert not phantom.exists(), "save() must not write a leaf-name-guessed phantom file"
    assert sorted(p.name for p in model_dir.glob("*.bpmn")) == ["wfh-approval.bpmn"]


def test_detail_missing_model_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-missing", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-models/finance:does-not-exist",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404
    assert response.get_json()["error_code"] == "not_found"


def test_reviewer_detail_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-detail", groups=["t1:reviewer"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404
    assert response.get_json()["error_code"] == "not_found"


def test_editor_reads_process_model_file_content(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-file-read", groups=["t1:editor"], tenant_id="t1"
    )

    bpmn = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert bpmn.status_code == 200
    assert bpmn.mimetype == "application/xml"
    assert b"<?xml" in bpmn.data

    schema = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-form-schema.json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert schema.status_code == 200
    assert schema.mimetype == "application/json"
    assert schema.data == b"{}"


@pytest.mark.parametrize("encoded", [None, "not base64!"], ids=["null", "invalid-base64"])
def test_reading_corrupt_versioned_file_returns_an_api_error(client, db_session, tmp_path, monkeypatch, encoded):
    from m8flow_backend.catalog import default_bpmn_xml, versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="editor-file-read", groups=["t1:editor"], tenant_id="t1",
    )
    contents = versions.snapshot({"corrupt.bpmn": default_bpmn_xml(process_id="corrupt").encode()})
    contents["files"]["broken.json"] = encoded
    versions.initialize(db_session, "t1", "finance/corrupt", contents, display_name="Corrupt file")
    db_session.commit()

    base = "/v1.0/m8flow/process-models/finance:corrupt"
    for path in (base, f"{base}/files/broken.json"):
        response = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 400, response.json
        assert response.json["error_code"] == "invalid_file_content"


def test_read_file_missing_file_or_model_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-file-404", groups=["t1:editor"], tenant_id="t1"
    )

    missing_file = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/does-not-exist.bpmn",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing_file.status_code == 404
    assert missing_file.get_json()["error_code"] == "not_found"

    missing_model = client.get(
        "/v1.0/m8flow/process-models/finance:does-not-exist/files/whatever.bpmn",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing_model.status_code == 404


def test_reviewer_read_file_is_404(client, db_session, tmp_path, monkeypatch):
    """Same 404-for-denied convention as the detail endpoint, not 403."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-file", groups=["t1:reviewer"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


def test_read_file_path_traversal_is_rejected(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-traversal", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/sub/evil.txt",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "invalid_file_name"


def test_editor_saves_non_bpmn_file_without_git_commit(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-save-json", groups=["t1:editor"], tenant_id="t1"
    )
    model_dir = tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval"
    subprocess_run = __import__("subprocess").run
    subprocess_run(["git", "init"], cwd=model_dir, capture_output=True)
    subprocess_run(["git", "config", "user.email", "test@example.test"], cwd=model_dir, capture_output=True)
    subprocess_run(["git", "config", "user.name", "Test"], cwd=model_dir, capture_output=True)

    response = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-form-schema.json",
        data=b'{"updated": true}',
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["name"] == "invoice-form-schema.json"
    assert body["size_bytes"] == len(b'{"updated": true}')

    saved = _get_model_file(client, {"Authorization": f"Bearer {token}"},
                            "finance:invoice-approval", "invoice-form-schema.json")
    assert saved.json == {"updated": True}
    assert (model_dir / "invoice-form-schema.json").read_text(encoding="utf-8") == "{}"

    log = subprocess_run(
        ["git", "log", "--oneline"], cwd=model_dir, capture_output=True, text=True
    )
    assert log.returncode != 0
    assert "invoice-form-schema.json" not in log.stdout


def test_editor_saves_bpmn_as_a_draft_without_a_runtime_import(client, db_session, tmp_path, monkeypatch):
    from sqlalchemy import func, select
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-save-bpmn", groups=["t1:editor"], tenant_id="t1"
    )
    xml = VALID_BPMN.read_bytes()
    headers = {"Authorization": f"Bearer {token}"}
    response = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn",
        data=xml,
        headers=headers,
        content_type="application/octet-stream",
    )
    assert response.status_code == 200
    assert response.json["published_version"] == 1
    assert response.json["draft_version"] == 2
    assert _get_model_file(client, headers, "finance:invoice-approval", "invoice-approval.bpmn").data == xml
    assert db_session.scalar(select(func.count()).select_from(BpmnProcessDefinitionModel)) == 0


_PUBLISHED_WITH_CONVERSATION = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
    '<bpmn:globalConversation id="talk"/><bpmn:process id="{process}" isExecutable="true">'
    '<bpmn:startEvent id="begin"/><bpmn:endEvent id="finish"/>'
    '<bpmn:sequenceFlow id="flow" sourceRef="begin" targetRef="finish"/></bpmn:process></bpmn:definitions>'
)


@pytest.mark.parametrize("storage", ["on-disk", "versioned"])
def test_model_published_before_the_conversation_rule_still_starts(client, db_session, tmp_path, monkeypatch, storage):
    from m8flow_backend.catalog import versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="start-legacy-conversation", groups=["t1:editor"], tenant_id="t1",
        seed_permissions=True,
    )
    if storage == "on-disk":
        model = "finance:invoice-approval"
        (tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval" / "invoice-approval.bpmn").write_text(
            _PUBLISHED_WITH_CONVERSATION.format(process="simple_approval"), encoding="utf-8",
        )
    else:
        model = "finance:legacy-conversation"
        versions.initialize(
            db_session, "t1", "finance/legacy-conversation",
            versions.snapshot({
                "legacy-conversation.bpmn": _PUBLISHED_WITH_CONVERSATION.format(process="legacy").encode(),
            }),
            display_name="Legacy conversation", status="published",
        )
        db_session.commit()

    response = client.post(
        f"/v1.0/m8flow/process-models/{model}/start", headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201, response.get_json()


def test_save_file_missing_model_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-save-404", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.put(
        "/v1.0/m8flow/process-models/finance:does-not-exist/files/whatever.json",
        data=b"{}",
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 404


def test_save_file_empty_body_is_400(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-save-empty", groups=["t1:editor"], tenant_id="t1"
    )

    response = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-form-schema.json",
        data=b"",
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "missing_content"


def test_save_file_path_traversal_is_rejected(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="editor-save-traversal", groups=["t1:editor"], tenant_id="t1"
    )

    # A non-leaf (slash-bearing) file name must be rejected by the controller's
    # validate_leaf_file_name guard. NB: a literal "../" vector is collapsed by
    # the ASGI transport (Starlette/uvicorn, like most HTTP clients/proxies)
    # before it reaches the app, so a subdir-style name is the vector that
    # actually exercises the guard here.
    response = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/sub/evil.json",
        data=b"{}",
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "invalid_file_name"


def test_reviewer_save_file_is_403(client, db_session, tmp_path, monkeypatch):
    """Write op: denied is 403, unlike the read endpoints' 404-for-denied."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-save", groups=["t1:reviewer"], tenant_id="t1"
    )

    response = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-form-schema.json",
        data=b"{}",
        headers={"Authorization": f"Bearer {token}"},
        content_type="application/octet-stream",
    )
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "permission_denied"


def _import_definition(db_session, *, tenant_id: str, user_id: int, model_id: str) -> None:
    """Save a real BPMN the way the designer does -- spec file and definition
    together -- since workflow.start runs the model's file on disk."""
    from m8flow_backend import catalog

    catalog.save(
        db_session,
        path=model_id,
        xml=VALID_BPMN.read_text(encoding="utf-8"),
        tenant_id=tenant_id,
        user_id=user_id,
    )
    db_session.commit()


@pytest.fixture(params=["designer", "v2", "thin"])
def start_invoice(request, client):
    def post(headers, **options):
        if request.param == "thin":
            return client.post(
                "/v1.0/process-instances",
                headers=headers,
                json={"process_model_identifier": "finance/invoice-approval", **options},
            )
        version = "v2.0" if request.param == "v2" else "v1.0"
        return client.post(
            f"/{version}/m8flow/process-models/finance:invoice-approval/start",
            headers=headers,
            json=options or None,
        )

    return post


@pytest.mark.parametrize("single_pool", [False, True])
def test_editor_starts_process_instance(start_invoice, db_session, client, tmp_path, monkeypatch, single_pool):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="starter", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    _import_definition(db_session, tenant_id="t1", user_id=user.id, model_id="finance/invoice-approval")
    if single_pool:
        xml = VALID_BPMN.read_text(encoding="utf-8").replace(
            "</bpmn:definitions>",
            '<bpmn:collaboration id="SinglePool"><bpmn:participant id="Pool" '
            'processRef="simple_approval"/></bpmn:collaboration></bpmn:definitions>',
        )
        primary = tmp_path / "bpmn/t1/finance/invoice-approval/invoice-approval.bpmn"
        primary.write_text(xml, encoding="utf-8")

    response = start_invoice({"Authorization": f"Bearer {token}"})
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert isinstance(body["id"], int)
    assert "collaboration_correlation_key" not in body

    # The instance is really persisted and tenant-scoped.
    from m8flow_core.models.process_instance import ProcessInstanceModel

    instance = db_session.get(ProcessInstanceModel, body["id"])
    assert instance is not None
    assert instance.m8f_tenant_id == "t1"
    assert instance.process_model_identifier == "finance/invoice-approval"


_BUSINESS_KEY_HEADER = "X-M8FLOW-Business-Key"


def _invoice_starter(client, db_session, tmp_path, monkeypatch, *, tenant_id="t1", xml=None):
    """Request headers of an editor whose tenant has a startable invoice model."""
    from m8flow_backend import catalog

    _seed_catalog(tmp_path, monkeypatch, tenant_id=tenant_id)
    user, token = _login_user(
        client, db_session, username=f"starter-{tenant_id}", groups=[f"{tenant_id}:editor"],
        tenant_id=tenant_id, v1_role="admin",
    )
    catalog.save(
        db_session, path="finance/invoice-approval", xml=xml or VALID_BPMN.read_text(encoding="utf-8"),
        tenant_id=tenant_id, user_id=user.id,
    )
    db_session.commit()
    return {"Authorization": f"Bearer {token}"}


def _instance_count(db_session) -> int:
    from sqlalchemy import func, select

    from m8flow_core.models.process_instance import ProcessInstanceModel

    return db_session.scalar(select(func.count()).select_from(ProcessInstanceModel))


def _terminate(client, headers, instance_id):
    response = client.post(f"/v1.0/m8flow/process-instances/{instance_id}/terminate", headers=headers)
    assert response.status_code == 200, response.get_json()


def test_same_business_key_starts_one_instance(start_invoice, client, db_session, tmp_path, monkeypatch):
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)

    first = start_invoice(headers, businessKey="ORD-1001")
    assert first.status_code == 201, first.get_json()
    assert first.get_json()["businessKey"] == "ORD-1001"

    second = start_invoice(headers, businessKey=" ORD-1001 ")
    assert second.status_code == 409
    assert second.get_json() == {
        "error_code": "duplicate_business_key",
        "message": "An active instance of finance:invoice-approval already has business key ORD-1001",
        "processInstanceId": first.get_json()["id"],
        "status": first.get_json()["status"],
    }
    assert _instance_count(db_session) == 1

    # Another key is another application, and a finished instance frees its key.
    assert start_invoice(headers, businessKey="ORD-1002").status_code == 201
    _terminate(client, headers, first.get_json()["id"])
    restarted = start_invoice(headers, businessKey="ORD-1001")
    assert restarted.status_code == 201, restarted.get_json()
    assert restarted.get_json()["id"] != first.get_json()["id"]


@pytest.mark.parametrize("body_key", [None, " ORD-1001"], ids=["header-only", "same-in-body"])
def test_business_key_header_starts_with_that_key(start_invoice, client, db_session, tmp_path, monkeypatch, body_key):
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)
    options = {} if body_key is None else {"businessKey": body_key}

    response = start_invoice({**headers, _BUSINESS_KEY_HEADER: "ORD-1001"}, **options)

    assert response.status_code == 201, response.get_json()
    assert response.get_json()["businessKey"] == "ORD-1001"
    assert start_invoice(headers, businessKey="ORD-1001").status_code == 409


def test_business_key_header_must_be_ascii(client, db_session, tmp_path, monkeypatch):
    """HTTP servers read header bytes as Latin-1, so this would store another key than the body does."""
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start",
        headers={**headers, _BUSINESS_KEY_HEADER: "ÖRD-1001".encode()},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "validation_error"
    assert _instance_count(db_session) == 0


def test_different_keys_in_header_and_body_are_rejected(start_invoice, client, db_session, tmp_path, monkeypatch):
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)

    response = start_invoice({**headers, _BUSINESS_KEY_HEADER: "ORD-1001"}, businessKey="ORD-1002")

    assert response.status_code == 400
    assert response.get_json()["error_code"] == "business_key_conflict"
    assert _instance_count(db_session) == 0


@pytest.mark.parametrize("sent_in", ["header", "body"])
@pytest.mark.parametrize("key", ["", "   ", "k" * 256], ids=["empty", "blank", "too-long"])
def test_invalid_business_key_is_rejected(start_invoice, client, db_session, tmp_path, monkeypatch, key, sent_in):
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)

    if sent_in == "header":
        response = start_invoice({**headers, _BUSINESS_KEY_HEADER: key})
    else:
        response = start_invoice(headers, businessKey=key)

    assert response.status_code == 400
    assert response.get_json()["error_code"] == "validation_error"
    assert _instance_count(db_session) == 0


@pytest.mark.parametrize("options", [{}, {"businessKey": None}], ids=["omitted", "null"])
def test_starts_without_a_business_key_do_not_collide(
    start_invoice, client, db_session, tmp_path, monkeypatch, options
):
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch)

    responses = [start_invoice(headers, **options) for _ in range(2)]

    assert [response.status_code for response in responses] == [201, 201]
    assert all("businessKey" not in response.get_json() for response in responses)
    assert _instance_count(db_session) == 2


def test_business_key_is_separate_for_each_tenant(start_invoice, client, db_session, tmp_path, monkeypatch):
    for tenant_id in ("t1", "t2"):
        headers = _invoice_starter(client, db_session, tmp_path, monkeypatch, tenant_id=tenant_id)
        response = start_invoice(headers, businessKey="ORD-1001")
        assert response.status_code == 201, response.get_json()


def test_failed_first_start_keeps_its_business_key_until_terminated(client, db_session, tmp_path, monkeypatch):
    from sqlalchemy import select

    from m8flow_core.models.process_instance import ProcessInstanceModel

    failing = VALID_BPMN.with_name("failing_script_start.bpmn").read_text(encoding="utf-8")
    headers = _invoice_starter(client, db_session, tmp_path, monkeypatch, xml=failing)

    def start():
        return client.post(
            "/v1.0/m8flow/process-models/finance:invoice-approval/start",
            headers=headers,
            json={"businessKey": "ORD-1001"},
        )

    assert start().status_code == 422
    instance_id = db_session.scalars(select(ProcessInstanceModel.id)).one()

    duplicate = start()
    assert duplicate.status_code == 409
    assert duplicate.get_json()["processInstanceId"] == instance_id

    _terminate(client, headers, instance_id)
    assert start().status_code == 422  # the key is free: this is a new instance, which fails the same way
    assert _instance_count(db_session) == 2


@pytest.mark.parametrize("process_ref", ["foreign:Order", "unbound:Order", "Missing", "Order", ""])
@pytest.mark.parametrize("versioned_model", [False, True], ids=["legacy", "versioned"])
@pytest.mark.parametrize(
    "options",
    [{}, {"bpmn_process_id": "Order"}, {"collaboration_correlation_key": "order-123"}],
    ids=["no-options", "participant", "correlation-key"],
)
def test_invalid_collaboration_cannot_start(
    start_invoice, client, db_session, tmp_path, monkeypatch, process_ref, options, versioned_model
):
    from lxml import etree
    from sqlalchemy import func, select
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend import workflow

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    xml = VALID_BPMN.with_name("order-fulfilment-collaboration.bpmn").read_text(encoding="utf-8")
    xml = xml.replace(
        'id="ExternalPool" name="External"',
        f'id="ExternalPool" name="External" xmlns:foreign="urn:foreign" processRef="{process_ref}"',
    )
    # Message events trigger an earlier unsupported-BPMN check. Exercise the
    # invalid-reference fall-through without relying on that separate guard.
    root = etree.fromstring(xml.encode("utf-8"))
    for event_definition in list(root.iter("{http://www.omg.org/spec/BPMN/20100524/MODEL}messageEventDefinition")):
        event_definition.getparent().remove(event_definition)
    xml = etree.tostring(root, encoding="unicode")
    primary = tmp_path / "bpmn/t1/finance/invoice-approval/invoice-approval.bpmn"
    primary.write_text(xml, encoding="utf-8")
    if versioned_model:
        from m8flow_backend.catalog import versions

        versions.import_legacy(db_session, "t1", "finance/invoice-approval")
        db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    # Invalid preview data must not break the model detail response.
    detail = client.get("/v1.0/m8flow/process-models/finance:invoice-approval", headers=headers)
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["collaboration_participants"] is None

    import_definition = Mock(side_effect=AssertionError("Invalid BPMN must not be imported"))
    initialize = Mock(wraps=workflow.api.InitializeProcessInstanceFromDefinitionCommand)
    monkeypatch.setattr(workflow, "import_definition", import_definition)
    monkeypatch.setattr(workflow.api, "InitializeProcessInstanceFromDefinitionCommand", initialize)

    response = start_invoice(headers, **options)

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error_code"] == "invalid_process_model"
    import_definition.assert_not_called()
    initialize.assert_not_called()
    assert db_session.scalar(select(func.count()).select_from(ProcessInstanceModel)) == 0


def test_collaboration_picker_and_start_use_published_release(
    start_invoice, client, db_session, tmp_path, monkeypatch
):
    from m8flow_core import api
    from m8flow_backend.catalog import versioned, versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    primary = tmp_path / "bpmn/t1/finance/invoice-approval/invoice-approval.bpmn"
    xml = VALID_BPMN.with_name("order-fulfilment-collaboration.bpmn").read_text(encoding="utf-8")
    primary.write_text(xml, encoding="utf-8")
    model = versions.import_legacy(db_session, "t1", "finance/invoice-approval")
    # Both the working copy and the legacy disk file now differ from the release.
    ordinary_xml = VALID_BPMN.read_bytes()
    versioned.write_file(model, primary.name, ordinary_xml)
    primary.write_bytes(ordinary_xml)
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}
    detail = client.get("/v1.0/m8flow/process-models/finance:invoice-approval", headers=headers)
    assert detail.status_code == 200, detail.get_json()
    assert [participant["id"] for participant in detail.get_json()["collaboration_participants"]] == ["Order", "Fulfilment"]

    response = start_invoice(headers)
    if hasattr(api.InitializeProcessInstanceFromDefinitionCommand, "collaboration_correlation_key"):
        assert response.status_code == 400, response.get_json()
        assert response.get_json()["error_code"] == "collaboration_participant_required"
    else:
        assert response.status_code == 409, response.get_json()
        assert response.get_json()["error_code"] == "collaboration_core_upgrade_required"


@pytest.mark.parametrize("start_option", ["bpmn_process_id", "collaboration_correlation_key"])
def test_single_process_start_rejects_collaboration_options(
    start_invoice, client, db_session, tmp_path, monkeypatch, start_option
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="starter", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )

    response = start_invoice({"Authorization": f"Bearer {token}"}, **{start_option: "Order"})

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error_code"] == "validation_error"


@pytest.mark.parametrize(
    ("status", "collaboration"),
    [("draft", True), ("paused", True), ("published", False), ("published", True)],
)
def test_only_model_detail_loads_collaboration_participants(
    client, db_session, tmp_path, monkeypatch, status, collaboration
):
    from m8flow_backend import catalog

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1"
    )
    model_dir = tmp_path / "bpmn/t1/finance/invoice-approval"
    metadata_path = model_dir / "process_model.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["status"] = status
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    if collaboration:
        xml = VALID_BPMN.with_name("order-fulfilment-collaboration.bpmn").read_text(encoding="utf-8")
        (model_dir / "invoice-approval.bpmn").write_text(xml, encoding="utf-8")

    headers = {"Authorization": f"Bearer {token}"}
    models_url = "/v1.0/m8flow/process-models"

    def fail_primary_bpmn_read(**_kwargs):
        pytest.fail("Listing models must not read the primary BPMN for collaboration participants")

    with monkeypatch.context() as patch:
        patch.setattr(catalog, "read_primary_bpmn", fail_primary_bpmn_read)
        listing = client.get(models_url, headers=headers)
    assert listing.status_code == 200, listing.get_json()
    row = next(model for model in listing.get_json() if model["id"] == "finance/invoice-approval")
    detail = client.get(f"{models_url}/finance:invoice-approval", headers=headers)
    assert detail.status_code == 200, detail.get_json()

    expected = None
    if status == "published" and collaboration:
        expected = [
            {"id": "Order", "name": "Order", "startable": True},
            {"id": "Fulfilment", "name": "Fulfilment", "startable": True},
        ]
    assert row["status"] == detail.get_json()["status"] == status
    assert "collaboration_participants" not in row
    assert detail.get_json()["collaboration_participants"] == expected


def test_collaboration_participant_selection_and_start(start_invoice, client, db_session, tmp_path, monkeypatch):
    from m8flow_core import api
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend.catalog import _reject_unsupported_constructs

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    xml = VALID_BPMN.with_name("order-fulfilment-collaboration.bpmn").read_text(encoding="utf-8")
    xml = xml.replace('processRef="orders:Order"', 'xmlns:local="urn:m8flow:orders" processRef="local:Order"')
    _reject_unsupported_constructs(xml)
    primary = tmp_path / "bpmn/t1/finance/invoice-approval/invoice-approval.bpmn"
    primary.write_text(xml, encoding="utf-8")
    headers = {"Authorization": f"Bearer {token}"}
    model_url = "/v1.0/m8flow/process-models/finance:invoice-approval"
    detail = client.get(model_url, headers=headers)
    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["collaboration_participants"] == [
        {"id": "Order", "name": "Order", "startable": True},
        {"id": "Fulfilment", "name": "Fulfilment", "startable": True},
    ]

    if not hasattr(api.InitializeProcessInstanceFromDefinitionCommand, "collaboration_correlation_key"):
        response = start_invoice(headers, bpmn_process_id="Order")
        assert response.status_code == 409, response.get_json()
        assert response.get_json()["error_code"] == "collaboration_core_upgrade_required"
        return

    missing = start_invoice(headers)
    assert missing.status_code == 400, missing.get_json()
    assert missing.get_json()["error_code"] == "collaboration_participant_required"
    bad = start_invoice(headers, bpmn_process_id="ExternalPool")
    assert bad.status_code == 404, bad.get_json()
    assert bad.get_json()["error_code"] == "collaboration_participant_not_found"

    key = " Order 123 "
    response = start_invoice(headers, bpmn_process_id="Fulfilment", collaboration_correlation_key=key)
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["collaboration_correlation_key"] == key
    instance = db_session.get(ProcessInstanceModel, body["id"])
    assert instance is not None
    assert {item.task_name for item in instance.active_work_items} == {"PrepareFulfilment"}

    response = start_invoice(headers, bpmn_process_id="Order")
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    generated_key = body["collaboration_correlation_key"]
    assert isinstance(generated_key, str) and generated_key.strip()
    assert generated_key != key
    instance = db_session.get(ProcessInstanceModel, body["id"])
    assert instance is not None
    assert instance.collaboration_correlation_key == generated_key

    primary.write_text(
        xml.replace(
            '<bpmn:startEvent id="FulfilmentStart"/>',
            '<bpmn:startEvent id="FulfilmentStart"><bpmn:timerEventDefinition>'
            '<bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:startEvent>',
        ),
        encoding="utf-8",
    )
    event_only = start_invoice(headers, bpmn_process_id="Fulfilment")
    assert event_only.status_code == 409, event_only.get_json()
    assert event_only.get_json()["error_code"] == "collaboration_participant_not_startable"


@pytest.mark.parametrize(
    ("options", "response_key"),
    [
        pytest.param(
            {"bpmn_process_id": "Order", "collaboration_correlation_key": "order-123"},
            "order-123",
            id="selected-participant",
        ),
        pytest.param({"bpmn_process_id": "Order"}, "generated-key", id="generated-key"),
        pytest.param({}, None, id="missing-participant"),
    ],
)
def test_v1_start_collaboration_contract(client, db_session, monkeypatch, options, response_key):
    from m8flow_backend import workflow
    from m8flow_backend.errors import ApiError

    user, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    start = Mock(
        return_value=SimpleNamespace(
            id=123, status="running", collaboration_correlation_key=response_key, business_key=None
        )
    )
    if response_key is None:
        start.side_effect = ApiError("collaboration_participant_required", "Choose a BPMN participant to start.", 400)
    monkeypatch.setattr(workflow, "start", start)

    response = client.post(
        "/v1.0/process-instances",
        headers={"Authorization": f"Bearer {token}"},
        json={"process_model_identifier": "finance/invoice-approval", **options},
    )

    start.assert_called_once()
    assert start.call_args.kwargs == {
        "tenant_id": "t1",
        "user_id": user.id,
        "process_model_identifier": "finance/invoice-approval",
        "submission_metadata": None,
        "bpmn_process_id": options.get("bpmn_process_id"),
        "collaboration_correlation_key": options.get("collaboration_correlation_key"),
        "business_key": None,
    }
    if response_key is None:
        assert response.status_code == 400, response.get_json()
        assert response.get_json()["error_code"] == "collaboration_participant_required"
    else:
        assert response.status_code == 201, response.get_json()
        assert response.get_json() == {"id": 123, "status": "running", "collaboration_correlation_key": response_key}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param("null", "Request body must be a JSON object.", id="null-body"),
        pytest.param("[]", "Request body must be a JSON object.", id="non-object"),
        pytest.param("{", "Request body must be a JSON object.", id="invalid-json"),
        pytest.param("{}", "process_model_identifier must be a nonblank string.", id="missing-identifier"),
        pytest.param(
            '{"process_model_identifier": null}',
            "process_model_identifier must be a nonblank string.",
            id="null-identifier",
        ),
        pytest.param(
            '{"process_model_identifier": 42}',
            "process_model_identifier must be a nonblank string.",
            id="non-string-identifier",
        ),
        pytest.param(
            '{"process_model_identifier": "  "}',
            "process_model_identifier must be a nonblank string.",
            id="blank-identifier",
        ),
    ],
)
def test_v1_start_rejects_invalid_request_body(client, db_session, monkeypatch, body, message):
    from m8flow_backend import workflow

    _, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    start = Mock()
    monkeypatch.setattr(workflow, "start", start)

    response = client.post(
        "/v1.0/process-instances",
        headers={"Authorization": f"Bearer {token}"},
        data=body,
        content_type="application/json",
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json() == {"error_code": "validation_error", "message": message}
    start.assert_not_called()


def test_start_is_refused_while_model_is_paused(client, db_session, tmp_path, monkeypatch):
    """Pausing blocks new starts. Guarded in workflow.start, so the
    thin/MCP start path is covered by the same rule, not just this route."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="starter-paused", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    _import_definition(db_session, tenant_id="t1", user_id=user.id, model_id="finance/invoice-approval")
    headers = {"Authorization": f"Bearer {token}"}

    paused = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers=headers,
        json={"status": "paused"},
    )
    assert paused.status_code == 200, paused.get_json()

    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start",
        headers=headers,
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_model_not_startable"

    # Republishing makes it startable again — pause is reversible.
    resumed = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers=headers,
        json={"status": "published"},
    )
    assert resumed.status_code == 200
    assert (
        client.post(
            "/v1.0/m8flow/process-models/finance:invoice-approval/start", headers=headers
        ).status_code
        == 201
    )


def test_start_is_refused_while_model_is_draft(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="starter-draft", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    _import_definition(db_session, tenant_id="t1", user_id=user.id, model_id="onboarding/new-hire")

    response = client.post(
        "/v1.0/m8flow/process-models/onboarding:new-hire/start",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_model_not_startable"


def test_pausing_does_not_disturb_running_instances(client, db_session, tmp_path, monkeypatch):
    """Pause blocks new starts only; work already in flight is untouched."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="pause-inflight", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    _import_definition(db_session, tenant_id="t1", user_id=user.id, model_id="finance/invoice-approval")
    headers = {"Authorization": f"Bearer {token}"}

    started = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start", headers=headers
    )
    assert started.status_code == 201
    instance_id = started.get_json()["id"]

    assert (
        client.put(
            "/v1.0/m8flow/process-models/finance:invoice-approval",
            headers=headers,
            json={"status": "paused"},
        ).status_code
        == 200
    )

    from m8flow_core.models.process_instance import ProcessInstanceModel

    db_session.expire_all()
    instance = db_session.get(ProcessInstanceModel, instance_id)
    assert instance is not None
    assert instance.status not in ("terminated", "suspended")


def test_update_process_model_rejects_invalid_status_transition(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="status-writer", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}

    # onboarding/new-hire is draft; draft -> paused is not a legal pair.
    bad = client.put(
        "/v1.0/m8flow/process-models/onboarding:new-hire",
        headers=headers,
        json={"status": "paused"},
    )
    assert bad.status_code == 400
    assert bad.get_json()["error_code"] == "invalid_status_transition"

    # An unknown status is rejected by the versioned OpenAPI enum before it reaches the
    # catalog; catalog's own invalid_status check still covers direct/MCP
    # callers that don't go through the schema (see the catalog status tests).
    unknown = client.put(
        "/v1.0/m8flow/process-models/onboarding:new-hire",
        headers=headers,
        json={"status": "archived"},
    )
    assert unknown.status_code == 400


def test_start_missing_model_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="starter2", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:does-not-exist/start",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


def test_reviewer_cannot_start_process_instance(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-start", groups=["t1:reviewer"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


def test_editor_deletes_process_model(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="deleter", groups=["t1:editor"], tenant_id="t1"
    )
    model_dir = tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval"
    assert model_dir.is_dir()

    response = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"deleted": True, "id": "finance/invoice-approval"}
    assert _stored_model(db_session, "t1", "finance/invoice-approval").deleted
    assert client.get(
        "/v1.0/m8flow/process-models/finance:invoice-approval", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 404


def test_deleting_versioned_process_model_updates_tombstone_revision(client, db_session, tmp_path, monkeypatch):
    from m8flow_backend.catalog import versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="versioned-model-deleter", groups=["t1:editor"], tenant_id="t1",
    )
    model_id = "finance/invoice-approval"
    model = versions.import_legacy(db_session, "t1", model_id)
    model.updated_at = previous_update = datetime(2020, 1, 1, tzinfo=UTC)
    previous_revision = model.working_revision
    db_session.commit()

    path = "/v1.0/m8flow/process-models/finance:invoice-approval"
    headers = {"Authorization": f"Bearer {token}", "If-Match": f'"{previous_revision}"'}
    response = client.delete(path, headers=headers)
    assert response.status_code == 200, response.json
    tombstone = _stored_model(db_session, "t1", model_id)
    assert tombstone.deleted
    assert tombstone.working_revision != previous_revision
    assert tombstone.updated_at.replace(tzinfo=UTC) > previous_update
    assert client.put(f"{path}/working-version", headers=headers, json={"operation": "discard"}).status_code == 404


@pytest.mark.parametrize("operation", ["create", "copy"])
def test_reuses_deleted_legacy_model_id(client, db_session, tmp_path, monkeypatch, operation):
    from m8flow_backend.catalog import versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(client, db_session, username="recreator", groups=["t1:editor"], tenant_id="t1")
    headers = {"Authorization": f"Bearer {token}"}
    base = "/v1.0/m8flow/process-models"
    model_id = "finance/invoice-approval"
    legacy = versions.import_legacy(db_session, "t1", model_id)
    old_generation = legacy.generation
    old_revision = legacy.working_revision
    db_session.commit()
    assert client.post(base, headers=headers, json={"group_id": "finance", "id": "source"}).status_code == 201
    assert client.post(base, headers=headers, json={"group_id": "finance", "id": "occupied"}).status_code == 201
    assert client.delete(f"{base}/finance:occupied", headers=headers).status_code == 200
    occupied = tmp_path / "bpmn" / "t1" / "finance" / "occupied"
    occupied.mkdir()
    (occupied / "process_group.json").write_text("{}", encoding="utf-8")

    def create_target(leaf):
        if operation == "copy":
            return client.post(f"{base}/finance:source/copy", headers=headers, json={"id": leaf})
        return client.post(base, headers=headers, json={"group_id": "finance", "id": leaf})

    live = create_target("invoice-approval")
    assert (live.status_code, live.json["error_code"]) == (409, "process_model_exists")
    collision = create_target("occupied")
    assert (collision.status_code, collision.json["error_code"]) == (409, "process_group_exists")

    assert client.delete(f"{base}/finance:invoice-approval", headers=headers).status_code == 200
    legacy_file = tmp_path / "bpmn" / "t1" / model_id / "invoice-approval.bpmn"
    assert legacy_file.is_file()
    recreated = create_target("invoice-approval")
    assert recreated.status_code == 201, recreated.json
    model = _stored_model(db_session, "t1", model_id)
    assert not model.deleted
    assert model.generation != old_generation
    assert model.working_revision != old_revision
    assert recreated.json["draft_version"] == 1
    assert recreated.json["published_version"] is None
    assert versions.release_by_reference(db_session, "t1", model_id, f"{old_generation}:1") is not None


def test_delete_blocked_when_instances_exist(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="deleter2", groups=["t1:editor"], tenant_id="t1"
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
    )
    db_session.commit()

    response = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_model_has_instances"
    # Model is untouched on disk.
    assert (tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval").is_dir()


def test_delete_missing_model_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="deleter3", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.delete(
        "/v1.0/m8flow/process-models/finance:nope",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


def test_reviewer_cannot_delete_process_model(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="reviewer-del", groups=["t1:reviewer"], tenant_id="t1"
    )
    response = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert (tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval").is_dir()


# Minimal BPMN that imports fine but has no start event, so starting it raises
# SpiffWorkflow's ValidationException("No start event found.") — which the host
# must surface as a clean 422, not a 500.
_NO_START_EVENT_BPMN = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'id="Defs_nostart" targetNamespace="http://bpmn.io/schema/bpmn">'
    '<bpmn:process id="finance/invoice-approval" isExecutable="true">'
    '<bpmn:task id="Task_1" name="Orphan task" />'
    '</bpmn:process>'
    '</bpmn:definitions>'
)


def test_start_unstartable_model_maps_to_422(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    from m8flow_backend import catalog

    user, token = _login_user(
        client, db_session, username="starter-nostart", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    catalog.save(
        db_session,
        path="finance/invoice-approval",
        xml=_NO_START_EVENT_BPMN,
        tenant_id="t1",
        user_id=user.id,
    )
    db_session.commit()

    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 422
    assert response.get_json()["error_code"] == "invalid_process_model"


def test_editor_creates_edits_and_deletes_process_group(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-writer", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post(
        "/v1.0/m8flow/process-groups",
        headers=headers,
        json={"id": "legal", "display_name": "Legal", "description": "Contracts"},
    )
    assert created.status_code == 201
    body = created.get_json()
    assert body["id"] == "legal"
    assert body["display_name"] == "Legal"
    assert body["description"] == "Contracts"
    assert body["model_count"] == 0
    group_dir = tmp_path / "bpmn" / "t1" / "legal"
    assert (group_dir / "process_group.json").is_file()

    nested = client.post(
        "/v1.0/m8flow/process-groups",
        headers=headers,
        json={"id": "finance/ap"},
    )
    assert nested.status_code == 201
    assert nested.get_json()["id"] == "finance/ap"
    assert nested.get_json()["display_name"] == "ap"

    updated = client.put(
        "/v1.0/m8flow/process-groups/legal",
        headers=headers,
        json={"display_name": "Legal Ops", "description": "Updated"},
    )
    assert updated.status_code == 200
    assert updated.get_json()["display_name"] == "Legal Ops"

    deleted = client.delete(
        "/v1.0/m8flow/process-groups/legal",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert deleted.get_json() == {"deleted": True, "id": "legal"}
    assert not group_dir.exists()


def test_create_process_group_rejects_duplicate_and_model_id(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-dup", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}

    duplicate = client.post(
        "/v1.0/m8flow/process-groups",
        headers=headers,
        json={"id": "finance"},
    )
    assert duplicate.status_code == 409
    assert duplicate.get_json()["error_code"] == "process_group_exists"

    as_model = client.post(
        "/v1.0/m8flow/process-groups",
        headers=headers,
        json={"id": "finance/invoice-approval"},
    )
    assert as_model.status_code == 409
    assert as_model.get_json()["error_code"] == "process_model_exists"


def test_create_process_group_rejects_path_traversal(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-trav", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "../t2/evil"},
    )
    assert response.status_code == 400
    assert not (tmp_path / "bpmn" / "t2" / "evil").exists()


def test_delete_process_group_blocked_when_instances_exist(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="group-del-inst", groups=["t1:editor"], tenant_id="t1"
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="finance/invoice-approval",
        start=int(time.time()),
    )
    db_session.commit()

    response = client.delete(
        "/v1.0/m8flow/process-groups/finance",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_group_has_instances"
    assert (tmp_path / "bpmn" / "t1" / "finance" / "invoice-approval").is_dir()


def test_delete_process_group_tombstones_published_and_legacy_models(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _, token = _login_user(
        client, db_session, username="group-delete-published", groups=["t1:editor"], tenant_id="t1",
        seed_permissions=True,
    )
    headers = {"Authorization": f"Bearer {token}"}
    base = "/v1.0/m8flow/process-models"
    path = f"{base}/finance:versioned"
    created = client.post(base, headers=headers, json={"group_id": "finance", "id": "versioned"})
    assert created.status_code == 201, created.json
    published = client.post(
        f"{path}/publish", headers={**headers, "If-Match": f'"{created.json["working_revision"]}"'},
    )
    assert published.status_code == 200, published.json
    assert published.json["published_version"] == 1
    assert _stored_model(db_session, "t1", "finance/invoice-approval") is None

    deleted = client.delete("/v1.0/m8flow/process-groups/finance", headers=headers)
    assert deleted.status_code == 200, deleted.json
    assert not (tmp_path / "bpmn" / "t1" / "finance").exists()
    for model_id in ("finance/versioned", "finance/invoice-approval"):
        assert _stored_model(db_session, "t1", model_id).deleted is True
    remaining = client.get(base, headers=headers)
    assert remaining.status_code == 200, remaining.json
    assert {row["id"] for row in remaining.json} == {"onboarding/new-hire"}
    assert client.post(f"{path}/start", headers=headers).status_code == 404


def test_editor_deletes_empty_process_group(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-empty-del", groups=["t1:editor"], tenant_id="t1"
    )
    archived = tmp_path / "bpmn" / "t1" / "archived"
    assert archived.is_dir()
    response = client.delete(
        "/v1.0/m8flow/process-groups/archived",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert not archived.exists()


def test_viewer_cannot_create_process_group(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-viewer", groups=["t1:viewer"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "legal"},
    )
    assert response.status_code == 403
    assert not (tmp_path / "bpmn" / "t1" / "legal").exists()


def test_super_admin_can_create_process_group_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-sa", groups=["super-admin"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-groups?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "legal", "m8f_tenant_id": "t1"},
    )
    assert response.status_code == 201, response.get_json()
    assert (tmp_path / "bpmn" / "t1" / "legal" / "process_group.json").is_file()


def test_super_admin_catalog_write_requires_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="group-sa-notenant", groups=["super-admin"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    response = client.post(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "legal"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_required"
    assert not (tmp_path / "bpmn" / "t1" / "legal").exists()


def test_super_admin_catalog_write_rejects_conflicting_body_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="group-sa-conflict", groups=["super-admin"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-groups?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "legal", "m8f_tenant_id": "t2"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_override_forbidden"
    assert not (tmp_path / "bpmn" / "t1" / "legal").exists()
    assert not (tmp_path / "bpmn" / "t2" / "legal").exists()


def test_process_group_writes_stay_in_the_active_tenant(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="group-iso", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-groups",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "legal"},
    )
    assert response.status_code == 201
    assert (tmp_path / "bpmn" / "t1" / "legal" / "process_group.json").is_file()
    assert not (tmp_path / "bpmn" / "t2" / "legal").exists()


def test_editor_creates_and_updates_process_model(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-writer", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={
            "group_id": "finance",
            "id": "expense-report",
            "display_name": "Expense Report",
            "description": "Submit expenses",
        },
    )
    assert created.status_code == 201, created.get_json()
    body = created.get_json()
    assert body["id"] == "finance/expense-report"
    assert body["display_name"] == "Expense Report"
    assert body["group_id"] == "finance"
    assert body["draft_version"] == 1
    xml = _get_model_file(client, headers, "finance:expense-report", "expense-report.bpmn").text
    assert "StartEvent_1" in xml
    assert 'id="expense-report"' in xml

    updated = client.put(
        "/v1.0/m8flow/process-models/finance:expense-report",
        headers=headers,
        json={"display_name": "Expenses", "description": "Updated"},
    )
    assert updated.status_code == 200
    assert updated.get_json()["display_name"] == "Expenses"
    assert updated.get_json()["description"] == "Updated"


def test_create_process_model_slugifies_id_from_display_name(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-slug", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "display_name": "Expense Report"},
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["id"] == "finance/expense-report"
    assert body["display_name"] == "Expense Report"
    assert body["draft_version"] == 1


def test_create_process_model_requires_id_or_display_name(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-noid", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "invalid_process_model"


def test_create_process_model_requires_existing_group(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-nogroup", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "missing", "id": "x"},
    )
    assert response.status_code == 404


def test_create_process_model_rejects_duplicate(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-dup", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "invoice-approval"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_model_exists"


def test_create_process_model_can_retry_after_a_failed_write(client, db_session, tmp_path, monkeypatch):
    from m8flow_backend.catalog import versions

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-write-fail", groups=["t1:editor"], tenant_id="t1",
    )
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"group_id": "finance", "id": "orphan-probe"}
    initialize = versions.initialize

    def fail_after_insert(*args, **kwargs):
        initialize(*args, **kwargs)
        raise RuntimeError("injected write failure")

    with monkeypatch.context() as patch:
        patch.setattr(versions, "initialize", fail_after_insert)
        failed = client.post("/v1.0/m8flow/process-models", headers=headers, json=payload)
        assert failed.status_code == 500
    assert _stored_model(db_session, "t1", "finance/orphan-probe") is None

    retry = client.post("/v1.0/m8flow/process-models", headers=headers, json=payload)
    assert retry.status_code == 201, retry.get_json()
    assert retry.json["draft_version"] == 1


def test_update_process_model_primary_file(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-primary", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={"group_id": "archived", "id": "notes"},
    )
    assert created.status_code == 201, created.get_json()
    added = client.post(
        "/v1.0/m8flow/process-models/archived:notes/files", headers=headers, json={"file_name": "other.bpmn"},
    )
    assert added.status_code == 201

    ok = client.put(
        "/v1.0/m8flow/process-models/archived:notes",
        headers=headers,
        json={"primary_file_name": "other.bpmn"},
    )
    assert ok.status_code == 200
    missing = client.put(
        "/v1.0/m8flow/process-models/archived:notes",
        headers=headers,
        json={"primary_file_name": "nope.bpmn"},
    )
    assert missing.status_code == 400
    assert missing.get_json()["error_code"] == "invalid_primary_file"


def test_viewer_cannot_create_process_model(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-viewer", groups=["t1:viewer"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "x"},
    )
    assert response.status_code == 403


def test_super_admin_can_create_process_model_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client,
        db_session,
        username="model-sa",
        groups=["super-admin"],
        tenant_id="t1",
        v1_role="admin",
    )
    response = client.post(
        "/v1.0/m8flow/process-models?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "sa-model", "m8f_tenant_id": "t1"},
    )
    assert response.status_code == 201, response.get_json()
    assert _stored_model(db_session, "t1", "finance/sa-model").status == "draft"


def test_super_admin_create_process_model_without_tenant_is_400(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-sa-notenant", groups=["super-admin"], tenant_id="t1"
    )
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "x"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "tenant_required"
    assert not (tmp_path / "bpmn" / "t1" / "finance" / "x").exists()


def test_process_model_create_stays_in_the_active_tenant(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="model-iso", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    response = client.post(
        "/v1.0/m8flow/process-models",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "only-t1"},
    )
    assert response.status_code == 201, response.get_json()
    assert _stored_model(db_session, "t1", "finance/only-t1").status == "draft"
    assert _stored_model(db_session, "t2", "finance/only-t1") is None
    assert not (tmp_path / "bpmn" / "t2" / "finance" / "only-t1").exists()


def test_editor_copies_process_model_files_not_instances(client, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="model-copy", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={
            "group_id": "archived",
            "id": "notes",
            "display_name": "Notes",
            "description": "Keep me",
        },
    )
    assert created.status_code == 201, created.get_json()
    added = client.post(
        "/v1.0/m8flow/process-models/archived:notes/files",
        headers=headers,
        json={"file_name": "notes.md"},
    )
    assert added.status_code == 201, added.get_json()
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=user.id,
        process_model_identifier="archived/notes",
        start=int(time.time()),
    )
    db_session.commit()

    copied = client.post(
        "/v1.0/m8flow/process-models/archived:notes/copy",
        headers=headers,
        json={"id": "notes-copy", "display_name": "Notes copy"},
    )
    assert copied.status_code == 201, copied.get_json()
    body = copied.get_json()
    assert body["id"] == "archived/notes-copy"
    assert body["display_name"] == "Notes copy"
    assert body["description"] == "Keep me"
    assert body["group_id"] == "archived"
    source = _stored_model(db_session, "t1", "archived/notes")
    dest = _stored_model(db_session, "t1", "archived/notes-copy")
    assert set(dest.working["files"]) == {"notes.bpmn", "notes.md"}
    assert dest.working == source.working
    assert dest.display_name == "Notes copy"
    assert dest.working["primary_file_name"] == "notes.bpmn"
    assert dest.latest_version is None
    source_count = db_session.query(ProcessInstanceModel).filter_by(
        m8f_tenant_id="t1", process_model_identifier="archived/notes"
    ).count()
    dest_count = db_session.query(ProcessInstanceModel).filter_by(
        m8f_tenant_id="t1", process_model_identifier="archived/notes-copy"
    ).count()
    assert source_count == 1
    assert dest_count == 0


def test_copy_process_model_rejects_duplicate(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-copy-dup", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/copy",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "invoice-approval"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "process_model_exists"


def test_copy_process_model_missing_source_is_404(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-copy-404", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:missing/copy",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "notes-copy"},
    )
    assert response.status_code == 404


def test_viewer_cannot_copy_process_model(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="model-copy-viewer", groups=["t1:viewer"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/copy",
        headers={"Authorization": f"Bearer {token}"},
        json={"id": "x"},
    )
    assert response.status_code == 403
    assert not (tmp_path / "bpmn" / "t1" / "finance" / "x").exists()


def test_super_admin_can_copy_process_model_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client,
        db_session,
        username="model-copy-sa",
        groups=["super-admin"],
        tenant_id="t1",
        v1_role="admin",
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models?tenantId=t1",
        headers=headers,
        json={
            "group_id": "archived",
            "id": "notes",
            "display_name": "Notes",
            "m8f_tenant_id": "t1",
        },
    )
    assert created.status_code == 201, created.get_json()
    response = client.post(
        "/v1.0/m8flow/process-models/archived:notes/copy?tenantId=t1",
        headers=headers,
        json={"id": "sa-copy", "display_name": "SA copy", "m8f_tenant_id": "t1"},
    )
    assert response.status_code == 201, response.get_json()
    assert "notes.bpmn" in _stored_model(db_session, "t1", "archived/sa-copy").working["files"]


def test_process_model_copy_stays_in_the_active_tenant(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="model-copy-iso", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={"group_id": "archived", "id": "notes"},
    )
    assert created.status_code == 201, created.get_json()
    response = client.post(
        "/v1.0/m8flow/process-models/archived:notes/copy",
        headers=headers,
        json={"id": "only-t1"},
    )
    assert response.status_code == 201, response.get_json()
    assert "notes.bpmn" in _stored_model(db_session, "t1", "archived/only-t1").working["files"]
    assert _stored_model(db_session, "t2", "archived/only-t1") is None
    assert not (tmp_path / "bpmn" / "t2" / "archived" / "only-t1").exists()


_SCRIPT_BPMN = """\
<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="scripted" isExecutable="true">
    <bpmn:startEvent id="StartEvent_1">
      <bpmn:outgoing>Flow_1</bpmn:outgoing>
    </bpmn:startEvent>
    <bpmn:scriptTask id="Script_1" name="Set x">
      <bpmn:incoming>Flow_1</bpmn:incoming>
      <bpmn:outgoing>Flow_2</bpmn:outgoing>
      <bpmn:script>x = 1</bpmn:script>
    </bpmn:scriptTask>
    <bpmn:endEvent id="EndEvent_1">
      <bpmn:incoming>Flow_2</bpmn:incoming>
    </bpmn:endEvent>
    <bpmn:sequenceFlow id="Flow_1" sourceRef="StartEvent_1" targetRef="Script_1" />
    <bpmn:sequenceFlow id="Flow_2" sourceRef="Script_1" targetRef="EndEvent_1" />
  </bpmn:process>
</bpmn:definitions>
"""


def test_editor_runs_bpmn_unit_tests(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="bpmn-tests", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={"group_id": "archived", "id": "notes"},
    )
    assert created.status_code == 201, created.get_json()
    added = client.post(
        "/v1.0/m8flow/process-models/archived:notes/files",
        headers=headers,
        json={
            "file_name": "test_notes.json",
            "content": json.dumps({"happy_path": {"expected_output_json": {}}}),
        },
    )
    assert added.status_code == 201, added.get_json()
    ran = client.post(
        "/v1.0/m8flow/process-models/archived:notes/tests/run",
        headers=headers,
    )
    assert ran.status_code == 200, ran.get_json()
    body = ran.get_json()
    assert body["all_passed"] is True
    assert len(body["passing"]) == 1
    assert body["passing"][0]["test_case_identifier"] == "happy_path"


def test_bpmn_unit_test_failure_is_reported(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="bpmn-tests-fail", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={"group_id": "archived", "id": "notes"},
    )
    assert created.status_code == 201, created.get_json()
    client.post(
        "/v1.0/m8flow/process-models/archived:notes/files",
        headers=headers,
        json={
            "file_name": "test_notes.json",
            "content": json.dumps({"mismatch": {"expected_output_json": {"x": 1}}}),
        },
    )
    ran = client.post(
        "/v1.0/m8flow/process-models/archived:notes/tests/run",
        headers=headers,
    )
    assert ran.status_code == 200, ran.get_json()
    body = ran.get_json()
    assert body["all_passed"] is False
    assert body["failing"][0]["test_case_identifier"] == "mismatch"


def test_viewer_cannot_run_bpmn_unit_tests(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="bpmn-tests-viewer", groups=["t1:viewer"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/tests/run",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


def test_super_admin_can_run_bpmn_unit_tests_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client,
        db_session,
        username="bpmn-tests-sa",
        groups=["super-admin"],
        tenant_id="t1",
        v1_role="admin",
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models?tenantId=t1",
        headers=headers,
        json={"group_id": "archived", "id": "notes", "m8f_tenant_id": "t1"},
    )
    assert created.status_code == 201, created.get_json()
    added = client.post(
        "/v1.0/m8flow/process-models/archived:notes/files?tenantId=t1",
        headers=headers,
        json={
            "file_name": "test_notes.json",
            "content": json.dumps({"happy_path": {"expected_output_json": {}}}),
            "m8f_tenant_id": "t1",
        },
    )
    assert added.status_code == 201, added.get_json()
    response = client.post(
        "/v1.0/m8flow/process-models/archived:notes/tests/run?tenantId=t1",
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["all_passed"] is True


def test_bpmn_unit_tests_404_without_test_files(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="bpmn-tests-empty", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/tests/run",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404
    assert response.get_json()["error_code"] == "no_test_cases"


def test_editor_creates_and_runs_script_unit_test(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="script-tests", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models",
        headers=headers,
        json={"group_id": "archived", "id": "scripted"},
    )
    assert created.status_code == 201, created.get_json()
    saved = client.put(
        "/v1.0/m8flow/process-models/archived:scripted/files/scripted.bpmn",
        data=_SCRIPT_BPMN.encode(), headers=headers, content_type="application/octet-stream",
    )
    assert saved.status_code == 200

    created_test = client.post(
        "/v1.0/m8flow/process-models/archived:scripted/script-unit-tests",
        headers=headers,
        json={
            "bpmn_task_identifier": "Script_1",
            "input_json": {},
            "expected_output_json": {"x": 1},
        },
    )
    assert created_test.status_code == 201, created_test.get_json()
    unit_id = created_test.get_json()["id"]
    listed = client.get(
        "/v1.0/m8flow/process-models/archived:scripted/script-unit-tests",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.get_json()["tests"][0]["id"] == unit_id
    stored = client.post(
        "/v1.0/m8flow/process-models/archived:scripted/script-unit-tests/run",
        headers=headers,
        json={"unit_test_id": unit_id},
    )
    assert stored.status_code == 200, stored.get_json()
    assert stored.get_json()["result"] is True
    ad_hoc = client.post(
        "/v1.0/m8flow/process-models/archived:scripted/script-unit-tests/run",
        headers=headers,
        json={"python_script": "x = 2", "input_json": {}, "expected_output_json": {"x": 2}},
    )
    assert ad_hoc.status_code == 200
    assert ad_hoc.get_json()["result"] is True


def test_super_admin_can_run_script_unit_test_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client,
        db_session,
        username="script-tests-sa",
        groups=["super-admin"],
        tenant_id="t1",
        v1_role="admin",
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/script-unit-tests/run?tenantId=t1",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "python_script": "x = 1",
            "input_json": {},
            "expected_output_json": {"x": 1},
            "m8f_tenant_id": "t1",
        },
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["result"] is True


def test_editor_adds_default_json_and_deletes_non_primary(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-add", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers=headers,
        json={"file_name": "notes.md"},
    )
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["name"] == "notes.md"
    assert _get_model_file(client, headers, "finance:invoice-approval", "notes.md").status_code == 200

    deleted = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/notes.md",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert _get_model_file(client, headers, "finance:invoice-approval", "notes.md").status_code == 404


def test_editor_adds_default_bpmn_file(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client,
        db_session,
        username="file-add-bpmn",
        groups=["t1:editor"],
        tenant_id="t1",
        v1_role="admin",
    )
    created = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers={"Authorization": f"Bearer {token}"},
        json={"file_name": "extra.bpmn"},
    )
    assert created.status_code == 201, created.get_json()
    xml = _get_model_file(client, {"Authorization": f"Bearer {token}"},
                          "finance:invoice-approval", "extra.bpmn").text
    assert "StartEvent_1" in xml
    assert 'id="extra"' in xml
    assert '<bpmn:manualTask id="Activity_1"' in xml


def test_create_file_rejects_duplicate_and_reserved(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-dup", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    duplicate = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers=headers,
        json={"file_name": "invoice-form-schema.json"},
    )
    assert duplicate.status_code == 409
    reserved = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers=headers,
        json={"file_name": "process_model.json"},
    )
    assert reserved.status_code == 400
    assert reserved.get_json()["error_code"] == "reserved_file_name"


def test_delete_primary_file_is_409(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-del-primary", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 409
    assert response.get_json()["error_code"] == "cannot_delete_primary"


def test_viewer_cannot_add_or_delete_file(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-viewer", groups=["t1:viewer"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers=headers,
        json={"file_name": "notes.md"},
    )
    assert created.status_code == 403
    deleted = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-form-schema.json",
        headers=headers,
    )
    assert deleted.status_code == 403


def test_super_admin_can_add_and_delete_file_with_concrete_tenant(
    client, db_session, tmp_path, monkeypatch
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-sa", groups=["super-admin"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files?tenantId=t1",
        headers=headers,
        json={"file_name": "notes.md", "m8f_tenant_id": "t1"},
    )
    assert created.status_code == 201, created.get_json()
    assert _get_model_file(client, headers, "finance:invoice-approval", "notes.md", tenant_id="t1").status_code == 200
    deleted = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/notes.md?tenantId=t1",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert _get_model_file(client, headers, "finance:invoice-approval", "notes.md", tenant_id="t1").status_code == 404
    assert _get_model_file(client, headers, "finance:invoice-approval", "invoice-form-schema.json",
                           tenant_id="t1").status_code == 200


def test_create_file_stays_in_the_active_tenant(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="file-iso", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers={"Authorization": f"Bearer {token}"},
        json={"file_name": "only-t1.md"},
    )
    assert response.status_code == 201, response.get_json()
    assert "only-t1.md" in _stored_model(db_session, "t1", "finance/invoice-approval").working["files"]
    assert _stored_model(db_session, "t2", "finance/invoice-approval") is None
    assert not (tmp_path / "bpmn" / "t2" / "finance" / "invoice-approval" / "only-t1.md").exists()


def test_create_file_upload_content(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-upload", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers={"Authorization": f"Bearer {token}"},
        json={"file_name": "readme.txt", "content": "hello"},
    )
    assert response.status_code == 201, response.get_json()
    saved = _get_model_file(client, {"Authorization": f"Bearer {token}"}, "finance:invoice-approval", "readme.txt")
    assert saved.text == "hello"


@pytest.mark.parametrize(
    ("content", "error_code"),
    [
        ("<?xml version='1.0'?><bpmn:definitions>", "invalid_process_model"),
        ("""<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
          <bpmn:process id="p"><bpmn:startEvent id="start"><bpmn:messageEventDefinition /></bpmn:startEvent></bpmn:process>
        </bpmn:definitions>""", "unsupported_bpmn"),
        ("""<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
          <bpmn:process id="p"><bpmn:startEvent id="start"><bpmn:compensateEventDefinition /></bpmn:startEvent></bpmn:process>
        </bpmn:definitions>""", "unsupported_bpmn"),
        ("""<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
          <bpmn:process id="p"><bpmn:startEvent id="start" /><bpmn:complexGateway id="gate" /></bpmn:process>
        </bpmn:definitions>""", "unsupported_bpmn"),
    ],
    ids=["malformed-xml", "unsupported-event", "unsupported-compensation-start", "unsupported-complex-gateway"],
)
def test_create_file_rejects_invalid_bpmn_upload(
    client, db_session, tmp_path, monkeypatch, content, error_code
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-invalid-bpmn", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files",
        headers=headers,
        json={"file_name": "invalid-upload.bpmn", "content": content},
    )

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error_code"] == error_code
    saved = _get_model_file(
        client, headers, "finance:invoice-approval", "invalid-upload.bpmn"
    )
    assert saved.status_code == 404


COMPENSATION_BPMN = (
    VALID_BPMN.parent / "compensation_event_subprocess" / "row41-compensation-event-subprocess.bpmn"
).read_text(encoding="utf-8")
_HANDLER_START = '<bpmn:subProcess id="Evt_comp"'
_HANDLER_END = '<bpmn:sequenceFlow id="Flow_Evt_refund_Evt_end" sourceRef="Evt_refund" targetRef="Evt_end" /></bpmn:subProcess>'
_HANDLER_SPAN = slice(
    COMPENSATION_BPMN.index(_HANDLER_START), COMPENSATION_BPMN.index(_HANDLER_END) + len(_HANDLER_END)
)
_HANDLER = COMPENSATION_BPMN[_HANDLER_SPAN]
_HANDLER_COPY = _HANDLER.replace('id="', 'id="Copy_').replace('Ref="', 'Ref="Copy_')
_IN_PAYMENT = '<bpmn:sequenceFlow id="Flow_Sub_start_Sub_charge"'
_IN_HANDLER = '<bpmn:endEvent id="Evt_end" />'
_TOP_LEVEL = '<bpmn:userTask id="Task_confirm"'


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(
            lambda xml: xml[:_HANDLER_SPAN.start] + xml[_HANDLER_SPAN.stop:].replace(_TOP_LEVEL, _HANDLER + _TOP_LEVEL, 1),
            "Compensation event subprocess must belong to a regular embedded subprocess",
            id="top-level-handler",
        ),
        pytest.param(
            lambda xml: xml.replace(_IN_HANDLER, _IN_HANDLER + _HANDLER_COPY, 1),
            "Recursive compensation inside a compensation event subprocess is unsupported",
            id="handler-inside-handler",
        ),
        pytest.param(
            lambda xml: xml.replace(
                _IN_HANDLER,
                '<bpmn:endEvent id="Evt_end"><bpmn:compensateEventDefinition /></bpmn:endEvent>',
                1,
            ),
            "Recursive compensation inside a compensation event subprocess is unsupported",
            id="recursive-compensation-throw",
        ),
        pytest.param(
            lambda xml: xml.replace(_IN_PAYMENT, _HANDLER_COPY + _IN_PAYMENT, 1),
            "An activity must have exactly one compensation handler",
            id="duplicate-handlers",
        ),
        pytest.param(
            lambda xml: xml.replace(
                _TOP_LEVEL,
                '<bpmn:boundaryEvent id="Boundary_comp" attachedToRef="Sub_payment">'
                "<bpmn:compensateEventDefinition /></bpmn:boundaryEvent>"
                '<bpmn:scriptTask id="Task_refund" isForCompensation="true"><bpmn:script>pass</bpmn:script>'
                "</bpmn:scriptTask>"
                '<bpmn:association id="Assoc_comp" associationDirection="One" sourceRef="Boundary_comp" '
                'targetRef="Task_refund" />' + _TOP_LEVEL,
                1,
            ),
            "An activity must have exactly one compensation handler",
            id="boundary-and-event-subprocess-handlers",
        ),
        pytest.param(
            lambda xml: xml.replace(
                _IN_PAYMENT, '<bpmn:sequenceFlow id="Flow_cross" sourceRef="Evt_void" targetRef="Sub_end" />'
                + _IN_PAYMENT, 1,
            ),
            "Compensation event subprocess cannot have external sequence flows",
            id="flow-crossing-handler-boundary",
        ),
    ],
)
def test_save_rejects_invalid_compensation_event_subprocess(
    client, db_session, tmp_path, monkeypatch, mutate, message
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="compensation-save", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    path = "/v1.0/m8flow/process-models/finance:invoice-approval"
    detail = client.get(path, headers=headers)
    assert detail.status_code == 200, detail.json
    original = _get_model_file(client, headers, "finance:invoice-approval", "invoice-approval.bpmn").data
    source = mutate(COMPENSATION_BPMN)
    assert source != COMPENSATION_BPMN

    response = client.put(
        f"{path}/files/invoice-approval.bpmn",
        headers={**headers, "If-Match": '"' + detail.json["working_revision"] + '"'},
        content_type="application/octet-stream",
        data=source.encode(),
    )

    assert response.status_code == 400, response.json
    assert response.json["error_code"] == "unsupported_bpmn"
    assert response.json["message"] == message
    assert _get_model_file(client, headers, "finance:invoice-approval", "invoice-approval.bpmn").data == original
    assert client.get(path, headers=headers).json["working_revision"] == detail.json["working_revision"]


@pytest.mark.parametrize(("construct", "message"), [
    ("conversationLink", 'Conversations are not supported: conversationLink "node"'),
    ("choreographyTask", 'Choreographies are not supported: choreographyTask "node"'),
])
@pytest.mark.parametrize("route", ["save", "upload"])
def test_bpmn_with_modeling_only_construct_is_refused_by_the_route(
    client, db_session, tmp_path, monkeypatch, route, construct, message,
):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-modeling-only", groups=["t1:editor"], tenant_id="t1"
    )
    headers = {"Authorization": f"Bearer {token}"}
    xml = (
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">'
        f'<bpmn:collaboration id="collab"><bpmn:participant id="shop" processRef="simple_approval"/>'
        f'<bpmn:{construct} id="node"/></bpmn:collaboration>'
        '<bpmn:process id="simple_approval" isExecutable="true"><bpmn:startEvent id="begin"/></bpmn:process>'
        '</bpmn:definitions>'
    )
    base = "/v1.0/m8flow/process-models/finance:invoice-approval/files"
    if route == "save":
        name = "invoice-approval.bpmn"
        before = _get_model_file(client, headers, "finance:invoice-approval", name).data
        response = client.put(f"{base}/{name}", data=xml, headers=headers, content_type="application/octet-stream")
    else:
        name, before = "modeling-only.bpmn", None
        response = client.post(base, headers=headers, json={"file_name": name, "content": xml})

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error_code"] == "unsupported_bpmn"
    assert message in response.get_json()["message"]
    saved = _get_model_file(client, headers, "finance:invoice-approval", name)
    assert saved.data == before if before is not None else saved.status_code == 404


def test_delete_file_path_traversal_is_rejected(client, db_session, tmp_path, monkeypatch):
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _user, token = _login_user(
        client, db_session, username="file-del-trav", groups=["t1:editor"], tenant_id="t1"
    )
    response = client.delete(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/sub/evil.txt",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.get_json()["error_code"] == "invalid_file_name"


def test_super_admin_creates_model_in_a_tenant_they_never_logged_into(
    client, db_session, tmp_path, monkeypatch
):
    """The reported bug: super-admin logs into t1, a NEW tenant t2 is created
    (a bare tenant row -- no membership, no v1 role, exactly what
    keycloak_controller.create_realm leaves behind), then a model is created in
    t2. m8flow-core's ensure_user_belongs_to_tenant used to 403 this with
    "User N does not belong to tenant t2": the super-admin's
    realm_identifier is still t1 and their service realm is the shared
    realm, so neither intersects t2's {id, slug}.

    Note this cannot be written with _login_user(tenant_id="t2") -- that calls
    ensure_membership for t2 and hides the bug, which is why every existing
    super-admin write test passed.
    """
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    user, token = _login_user(
        client, db_session, username="sa-cross", groups=["super-admin"], tenant_id="t1"
    )
    # The new tenant exists, but nobody -- not even its creator -- is a member.
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()

    response = client.post(
        "/v1.0/m8flow/process-models?tenantId=t2",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "sa-cross-model", "m8f_tenant_id": "t2"},
    )
    assert response.status_code == 201, response.get_json()
    assert _stored_model(db_session, "t2", "finance/sa-cross-model").status == "draft"

    # The scoped grant must not outlive the request: no persisted membership.
    db_session.expire_all()
    refreshed = db_session.get(type(user), user.id)
    assert refreshed.external_user_id is None
    assert refreshed.realm_identifier == "t1"


def test_super_admin_saves_and_copies_in_another_tenant(
    client, db_session, tmp_path, monkeypatch
):
    """The fix sits in workflow.import_definition, the funnel every catalog
    write shares -- so saving a BPMN file and copying a model into a tenant the
    super-admin never logged into work too, not just create.
    """
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="sa-cross-write", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    saved = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn?tenantId=t2",
        data=VALID_BPMN.read_bytes(),
        headers=headers,
        content_type="application/octet-stream",
    )
    assert saved.status_code == 200, saved.get_json()

    copied = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/copy?tenantId=t2",
        headers=headers,
        json={"group_id": "finance", "id": "invoice-copy", "m8f_tenant_id": "t2"},
    )
    assert copied.status_code == 201, copied.get_json()


def test_non_super_admin_still_cannot_write_into_another_tenant(
    client, db_session, tmp_path, monkeypatch
):
    """The membership scope is super-admin-only: a plain editor in t1 targeting
    t2 must still be refused. Guards tenant isolation against the fix above.
    """
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="editor-cross", groups=["t1:editor"], tenant_id="t1",
        v1_role="admin",
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()

    response = client.post(
        "/v1.0/m8flow/process-models?tenantId=t2",
        headers={"Authorization": f"Bearer {token}"},
        json={"group_id": "finance", "id": "editor-cross-model", "m8f_tenant_id": "t2"},
    )
    # The ?tenantId/body override is super-admin-only: require_catalog_write_tenant_id
    # ignores both for a regular user and falls back to their own cookie tenant.
    # So the write lands in t1 (their own tenant) and NEVER in t2 -- the editor
    # cannot reach another tenant, with or without the membership scope.
    # Nothing reaches t2, with or without the membership scope.
    assert not (tmp_path / "bpmn" / "t2" / "finance" / "editor-cross-model").exists()
    # The override is ignored rather than rejected: the write is redirected to
    # the editor's OWN cookie tenant, so the response is a 201 against t1.
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["tenant_id"] == "t1"
    assert _stored_model(db_session, "t1", "finance/editor-cross-model").status == "draft"
    assert _stored_model(db_session, "t2", "finance/editor-cross-model") is None


def test_super_admin_starts_instance_in_a_tenant_they_never_logged_into(
    client, db_session, tmp_path, monkeypatch
):
    """Start is a write like create: a super-admin acting in a tenant they did
    not log into must not hit core's tenant-membership guard."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    _user, token = _login_user(
        client, db_session, username="sa-start-cross", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    headers = {"Authorization": f"Bearer {token}"}

    # Give t2 a real, startable definition first (also exercises the create fix).
    saved = client.put(
        "/v1.0/m8flow/process-models/finance:invoice-approval/files/invoice-approval.bpmn?tenantId=t2",
        data=VALID_BPMN.read_bytes(),
        headers=headers,
        content_type="application/octet-stream",
    )
    assert saved.status_code == 200, saved.get_json()

    published = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/publish?tenantId=t2",
        headers={**headers, "If-Match": saved.json["working_revision"]},
    )
    assert published.status_code == 200, published.json

    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    start_path = "/v1.0/m8flow/process-models/finance:invoice-approval/start"
    permissions = client.post(
        "/v1.0/permissions-check", headers=headers, json={"requests_to_check": {start_path: ["POST"]}},
    )
    assert permissions.status_code == 200, permissions.json
    assert permissions.json["results"][start_path]["POST"] is True

    started = client.post(f"{start_path}?tenantId=t2", headers=headers)
    assert started.status_code == 201, started.get_json()


def test_super_admin_membership_scope_reverts_when_the_write_fails(
    client, db_session, tmp_path, monkeypatch
):
    """The scoped grant must be reverted even when the core command raises --
    otherwise a failed start would leave the super-admin a permanent member of
    the target tenant.
    """
    from m8flow_core.models.user import UserModel

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t2")
    user, token = _login_user(
        client, db_session, username="sa-revert", groups=["super-admin"], tenant_id="t1"
    )
    ensure_tenant(db_session, tenant_id="t2", slug="t2")
    db_session.commit()
    user_id = user.id

    # t2's seeded .bpmn is a stub with no start event, so core raises.
    response = client.post(
        "/v1.0/m8flow/process-models/finance:invoice-approval/start?tenantId=t2",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code >= 400, response.get_json()

    db_session.expire_all()
    refreshed = db_session.get(UserModel, user_id)
    assert refreshed.external_user_id is None
    assert refreshed.realm_identifier == "t1"


def test_submitter_model_detail_hides_files_metrics_and_other_users_instances(
    client, db_session, tmp_path, monkeypatch
):
    """a submitter's process-model detail carries no files and no
    tenant-wide run metrics, lists only their own recent instances, and file and
    script-unit-test reads are 404. Editor and viewer keep the files but, since
    also see only their own instances and no tenant-wide metrics."""
    from m8flow_backend.identity import import_yaml

    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    editor, editor_token = _login_user(
        client, db_session, username="editor-534", groups=["t1:editor"], tenant_id="t1"
    )
    _viewer, viewer_token = _login_user(
        client, db_session, username="viewer-534", groups=["t1:viewer"], tenant_id="t1"
    )
    submitter, submitter_token = _login_user(
        client, db_session, username="submitter-534", groups=["t1:submitter"], tenant_id="t1"
    )
    import_yaml(db_session, tenant_id="t1")
    now = int(time.time())
    own = _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=submitter.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 30,
    )
    _seed_instance(
        db_session,
        tenant_id="t1",
        initiator_id=editor.id,
        process_model_identifier="finance/invoice-approval",
        start=now - 60,
    )
    db_session.commit()

    def get(url, token):
        return client.get(url, headers={"Authorization": f"Bearer {token}"})

    detail_url = "/v1.0/m8flow/process-models/finance:invoice-approval"
    file_url = f"{detail_url}/files/invoice-approval.bpmn"
    unit_tests_url = f"{detail_url}/script-unit-tests"

    response = get(detail_url, submitter_token)
    assert response.status_code == 200
    body = response.get_json()
    assert body["display_name"] == "Invoice Approval"
    assert body["files"] == []
    assert (body["last_run_at"], body["running_now"], body["runs_30d"]) == (None, None, None)
    assert [row["id"] for row in body["recent_instances"]] == [own.id]
    assert get(file_url, submitter_token).status_code == 404
    assert get(unit_tests_url, submitter_token).status_code == 404
    listed = {row["id"]: row for row in get("/v1.0/m8flow/process-models", submitter_token).get_json()}
    assert listed["finance/invoice-approval"]["runs_30d"] is None
    assert listed["finance/invoice-approval"]["last_run_at"] is None

    for token, recent_started_by in ((editor_token, ["editor-534"]), (viewer_token, [])):
        body = get(detail_url, token).get_json()
        assert body["runs_30d"] is None
        assert [row["started_by"] for row in body["recent_instances"]] == recent_started_by
        assert "invoice-approval.bpmn" in {file["name"] for file in body["files"]}
        assert get(file_url, token).status_code == 200
        assert get(unit_tests_url, token).status_code == 200


def test_process_model_recent_instances_are_own_only_for_editor(client, db_session, tmp_path, monkeypatch):
    """an editor's Recent Instances on the process model page lists only
    instances they started and withholds tenant-wide run metrics; tenant-admin sees all."""
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    admin, admin_token = _login_user(
        client, db_session, username="admin-627-pm", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    editor, editor_token = _login_user(
        client, db_session, username="editor-627-pm", groups=["t1:editor"], tenant_id="t1"
    )
    now = int(time.time())
    for initiator in (admin, editor):
        _seed_instance(
            db_session,
            tenant_id="t1",
            initiator_id=initiator.id,
            process_model_identifier="finance/invoice-approval",
            start=now,
        )
    db_session.commit()

    def detail(token):
        response = client.get(
            "/v1.0/m8flow/process-models/finance:invoice-approval",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        return response.get_json()

    editor_body = detail(editor_token)
    assert [row["started_by"] for row in editor_body["recent_instances"]] == ["editor-627-pm"]
    assert editor_body["runs_30d"] is None
    assert len(detail(admin_token)["recent_instances"]) == 2


CONDITIONAL_START_BPMN = """<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" id="Defs" targetNamespace="urn:conditional-start">
  <bpmn:process id="simple_approval" isExecutable="true">
    <bpmn:startEvent id="StockLow"><bpmn:conditionalEventDefinition>
      <bpmn:condition xsi:type="bpmn:tFormalExpression">stock_level &lt; 10</bpmn:condition>
    </bpmn:conditionalEventDefinition></bpmn:startEvent>
    <bpmn:scriptTask id="Reorder"><bpmn:script>reorder_quantity = 100 - stock_level</bpmn:script></bpmn:scriptTask>
    <bpmn:manualTask id="Approve"/>
    <bpmn:endEvent id="Done"/>
    <bpmn:sequenceFlow id="f1" sourceRef="StockLow" targetRef="Reorder"/>
    <bpmn:sequenceFlow id="f2" sourceRef="Reorder" targetRef="Approve"/>
    <bpmn:sequenceFlow id="f3" sourceRef="Approve" targetRef="Done"/>
  </bpmn:process>
</bpmn:definitions>"""


def _conditional_start_model(client, db_session, tmp_path, monkeypatch, *, single_pool=False) -> dict[str, str]:
    _seed_catalog(tmp_path, monkeypatch, tenant_id="t1")
    user, token = _login_user(
        client, db_session, username="conditional-editor", groups=["t1:editor"], tenant_id="t1", v1_role="admin"
    )
    _import_definition(db_session, tenant_id="t1", user_id=user.id, model_id="finance/invoice-approval")
    primary = tmp_path / "bpmn/t1/finance/invoice-approval/invoice-approval.bpmn"
    xml = CONDITIONAL_START_BPMN
    if single_pool:
        xml = xml.replace(
            "</bpmn:definitions>",
            '<bpmn:collaboration id="SinglePool"><bpmn:participant id="Pool" '
            'processRef="simple_approval"/></bpmn:collaboration></bpmn:definitions>',
        )
    primary.write_text(xml, encoding="utf-8")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("single_pool", [False, True], ids=["process", "single-pool"])
def test_detail_lists_start_conditions(client, db_session, tmp_path, monkeypatch, single_pool):
    headers = _conditional_start_model(client, db_session, tmp_path, monkeypatch, single_pool=single_pool)

    detail = client.get("/v1.0/m8flow/process-models/finance:invoice-approval", headers=headers)

    assert detail.status_code == 200, detail.get_json()
    assert detail.get_json()["start_conditions"] == ["stock_level < 10"]


def test_conditional_start_runs_with_variables(start_invoice, client, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from sqlalchemy import select

    headers = _conditional_start_model(client, db_session, tmp_path, monkeypatch)

    response = start_invoice(headers, variables={"stock_level": 5})

    assert response.status_code == 201, response.get_json()
    metadata = db_session.execute(
        select(ProcessInstanceMetadataModel.key, ProcessInstanceMetadataModel.value).where(
            ProcessInstanceMetadataModel.process_instance_id == response.get_json()["id"]
        )
    ).all()
    assert ("stock_level", "5") in metadata


def test_start_variables_keep_their_types(start_invoice, client, db_session, tmp_path, monkeypatch):
    from m8flow_core.models.process_instance_metadata import ProcessInstanceMetadataModel
    from sqlalchemy import select

    from m8flow_backend import workflow

    headers = _conditional_start_model(client, db_session, tmp_path, monkeypatch)

    variables = {"stock_level": 5, "reference": "123", "urgent": True, "note": "it's " * 200}
    response = start_invoice(headers, variables=variables)

    assert response.status_code == 201, response.get_json()
    stored = dict(
        db_session.execute(
            select(ProcessInstanceMetadataModel.key, ProcessInstanceMetadataModel.value).where(
                ProcessInstanceMetadataModel.process_instance_id == response.get_json()["id"]
            )
        ).all()
    )
    assert stored == {"stock_level": "5", "reference": "123", "urgent": "true", "note": variables["note"][:255]}
    data = workflow._process_data(db_session, tenant_id="t1", process_instance_id=response.get_json()["id"])
    assert {key: data[key] for key in variables} == variables


@pytest.mark.parametrize("variables", [None, {"stock_level": 50}, {"other": 1}])
def test_unmet_start_condition_starts_nothing(start_invoice, client, db_session, tmp_path, monkeypatch, variables):
    from sqlalchemy import func, select
    from m8flow_core.models.process_instance import ProcessInstanceModel

    headers = _conditional_start_model(client, db_session, tmp_path, monkeypatch)

    response = start_invoice(headers, **({"variables": variables} if variables else {}))

    assert response.status_code == 422, response.get_json()
    assert response.get_json()["error_code"] == "start_condition_not_met"
    assert db_session.scalar(select(func.count()).select_from(ProcessInstanceModel)) == 0


@pytest.mark.parametrize(
    "variables",
    [
        ["stock_level"],
        {"1st": 1},
        {"class": 1},
        {f"v{i}": i for i in range(51)},
        {"stock_level": [5]},
        {"stock_level": None},
    ],
)
def test_start_rejects_invalid_variables(start_invoice, client, db_session, tmp_path, monkeypatch, variables):
    headers = _conditional_start_model(client, db_session, tmp_path, monkeypatch)

    response = start_invoice(headers, variables=variables)

    assert response.status_code == 400, response.get_json()
