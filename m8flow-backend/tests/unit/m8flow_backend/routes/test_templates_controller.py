# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
import uvicorn

from m8flow_backend.auth import encode_auth_token
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, import_yaml, sync_groups
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

MINIMAL_BPMN = b"""<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:process id="Process_1" isExecutable="true">
    <bpmn:startEvent id="StartEvent_1"/>
  </bpmn:process>
</bpmn:definitions>
"""
POC_BPMN = Path(__file__).resolve().parents[3] / "fixtures" / "invoice_approval_poc.bpmn"
COMPENSATION_BPMN = "row41-compensation-event-subprocess.bpmn"


@pytest.mark.parametrize("sample", [
    "row47-receive-task-correlation.bpmn",
    "row47b-receive-task-simple.bpmn",
    "mixed-receive.bpmn",
    "call-activity-receive-parent.bpmn",
])
def test_receive_task_template_import_create_and_publish(client, db_session, app, tmp_path, monkeypatch, sample):
    from lxml import etree

    from m8flow_backend.catalog import _core_delivers_receive_task_messages

    if not _core_delivers_receive_task_messages():
        pytest.skip("requires receive-task core release")
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)
    fixtures = POC_BPMN.parent / "receive_tasks"
    files = {sample: (fixtures / sample).read_bytes()}
    if sample in {"row47-receive-task-correlation.bpmn", "mixed-receive.bpmn"}:
        files.update({path.name: path.read_bytes() for path in fixtures.glob("*.json")})
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        for name, content in files.items():
            package.writestr(name, content)
    _admin, token = _login_user(client, db_session, username="receive-template-admin", groups=["t1:tenant-admin"], tenant_id="t1")
    imported = client.post(
        "/v1.0/m8flow/templates/import", data=archive.getvalue(), content_type="application/zip",
        headers=_headers(token, **{
            "X-Template-Key": "receive", "X-Template-Name": "Receive task", "X-Template-Visibility": "TENANT",
        }),
    )
    assert imported.status_code == 201, imported.json
    template_id = imported.json["id"]
    assert client.get(f"/v1.0/m8flow/templates/{template_id}/files/{sample}", headers=_headers(token)).data == files[sample]
    published = client.put(f"/v1.0/m8flow/templates/{template_id}", headers=_headers(token), json={"is_published": True})
    assert published.status_code == 200, published.json
    _editor, token = _login_user(client, db_session, username="receive-editor", groups=["t1:editor"], tenant_id="t1")
    created = client.post(
        f"/v1.0/m8flow/templates/{template_id}/create-process-model", headers=_headers(token),
        json={"process_group_id": "finance", "display_name": "Receive task", "process_model_id": "receive"},
    )
    assert created.status_code == 201, created.json
    path = "/v1.0/m8flow/process-models/finance:receive"
    detail = client.get(path, headers=_headers(token))
    assert detail.status_code == 200, detail.json
    for name, content in files.items():
        stored = client.get(f"{path}/files/{name}", headers=_headers(token)).data
        if name.endswith(".bpmn"):
            original_root, stored_root = etree.fromstring(content), etree.fromstring(stored)
            # Model creation assigns a fresh process ID; message contracts must survive it.
            for tag in ("message", "receiveTask", "correlationProperty", "correlationKey", "correlationSubscription"):
                qualified = "{http://www.omg.org/spec/BPMN/20100524/MODEL}" + tag
                assert [etree.tostring(node) for node in stored_root.iter(qualified)] == [
                    etree.tostring(node) for node in original_root.iter(qualified)
                ]
        else:
            assert stored == content
    published = client.post(path + "/publish", headers=_headers(token, **{"If-Match": '"' + detail.json["working_revision"] + '"'}))
    assert published.status_code == 200, published.json


def _login_user(client, db_session, *, username: str, groups: list[str], tenant_id: str):
    from m8flow_core.services.authorization import ensure_v1_role

    tenant = ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id, name=tenant_id)
    user = ensure_user(
        db_session,
        username=username,
        service="https://example.test/realms/m8flow",
        service_id=username,
    )
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=groups, tenant_id=tenant_id)
    import_yaml(db_session, tenant_id=tenant_id)
    ensure_v1_role(db_session, tenant_id=tenant_id, role_name="user", user_ids=(user.id,))
    db_session.commit()
    token = encode_auth_token(user=user)
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
    return user, token


def _headers(token: str, **extra) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _create_template(
    client, token, *, name: str, published: bool = False, bpmn: bytes = MINIMAL_BPMN, visibility: str = "TENANT"
):
    key = name.lower().replace(" ", "-")
    response = client.post(
        "/v1.0/m8flow/templates",
        files={"files": ("diagram.bpmn", bpmn, "application/xml")},
        headers=_headers(
            token,
            **{
                "X-Template-Key": key,
                "X-Template-Name": name,
                "X-Template-Visibility": visibility,
                "X-Template-Is-Published": "true" if published else "false",
            },
        ),
    )
    return response


@pytest.mark.parametrize("content_type", ["application/xml", "application/xml; charset=utf-8"])
def test_template_create_accepts_legacy_raw_xml_with_deprecation_headers(
    client, db_session, app, tmp_path, monkeypatch, content_type
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    _admin, token = _login_user(
        client, db_session, username="tenant-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/templates",
        data=MINIMAL_BPMN,
        content_type=content_type,
        headers=_headers(token, **{"X-Template-Key": "raw-xml", "X-Template-Name": "Raw XML"}),
    )
    assert response.status_code == 201, response.text
    assert response.get_json()["templateKey"] == "raw-xml"
    assert response.headers["Deprecation"] == "true"
    assert "multipart/form-data" in response.headers["Warning"]


def test_template_create_rejects_other_media_types_and_documents_legacy_xml(client, db_session):
    _admin, token = _login_user(
        client, db_session, username="tenant-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    response = client.post(
        "/v1.0/m8flow/templates",
        data=b"{}",
        content_type="application/json",
        headers=_headers(token, **{"X-Template-Key": "unsupported", "X-Template-Name": "Unsupported"}),
    )

    assert response.status_code == 415, response.text
    assert "multipart/form-data" in response.get_json()["message"]
    # Connexion rejects unsupported content types before the route runs. Its
    # generated error still lists application/xml as an accepted legacy type.
    assert "application/xml" in response.get_json()["message"]


@pytest.mark.parametrize(
    "content_type",
    ["application/xml;something-invalid", "application/xml; charset="],
)
def test_template_create_rejects_malformed_legacy_xml_content_type(
    client, db_session, app, tmp_path, monkeypatch, content_type
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    _admin, token = _login_user(
        client,
        db_session,
        username="tenant-admin-malformed-type",
        groups=["t1:tenant-admin"],
        tenant_id="t1",
    )
    response = client.post(
        "/v1.0/m8flow/templates",
        data=MINIMAL_BPMN,
        content_type=content_type,
        headers=_headers(
            token,
            **{"X-Template-Key": "malformed-type", "X-Template-Name": "Malformed Type"},
        ),
    )

    assert response.status_code == 415, response.text
    assert "multipart/form-data" in response.get_json()["message"]
    assert "application/xml" in response.get_json()["message"]


def test_template_create_rejects_missing_content_type(client, db_session):
    _admin, token = _login_user(
        client,
        db_session,
        username="tenant-admin-missing-type",
        groups=["t1:tenant-admin"],
        tenant_id="t1",
    )
    response = client.post(
        "/v1.0/m8flow/templates",
        data=MINIMAL_BPMN,
        headers=_headers(
            token,
            **{
                "Content-Type": "",
                "X-Template-Key": "missing-type",
                "X-Template-Name": "Missing Type",
            },
        ),
    )

    assert response.status_code == 415, response.text
    assert "multipart/form-data" in response.get_json()["message"]
    assert "application/xml" in response.get_json()["message"]


def test_template_create_accepts_charset_xml_over_live_http(
    client, db_session, app, connexion_app, tmp_path, monkeypatch
):
    """Exercise charset-qualified legacy XML over TCP through Uvicorn + Connexion."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    _admin, token = _login_user(
        client,
        db_session,
        username="tenant-admin-http",
        groups=["t1:tenant-admin"],
        tenant_id="t1",
    )

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(connexion_app, log_level="error", lifespan="off"))
    server_thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [listener]},
        daemon=True,
    )
    server_thread.start()

    try:
        deadline = time.monotonic() + 5
        while not server.started and server_thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "Uvicorn did not start before timeout"

        response = httpx.post(
            f"http://127.0.0.1:{port}/v1.0/m8flow/templates",
            content=MINIMAL_BPMN,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/xml; charset=utf-8",
                "Cookie": f"{SELECTED_TENANT_COOKIE_NAME}=t1",
                "X-Template-Key": "raw-xml-http",
                "X-Template-Name": "Raw XML over HTTP",
            },
            timeout=5,
        )
    finally:
        server.should_exit = True
        server_thread.join(timeout=5)
        listener.close()

    assert not server_thread.is_alive(), "Uvicorn did not stop cleanly"
    assert response.status_code == 201, response.text
    assert response.json()["templateKey"] == "raw-xml-http"
    assert response.headers["Deprecation"] == "true"
    assert "multipart/form-data" in response.headers["Warning"]


def test_list_create_publish_file_fork_restore_and_provenance(client, db_session, app, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)

    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    admin_headers = _headers(admin_token)

    created = _create_template(client, admin_token, name="Invoice Flow")
    assert created.status_code == 201, created.text
    draft = created.get_json()
    assert draft["isPublished"] is False
    assert draft["templateKey"] == "invoice-flow"
    template_id = draft["id"]

    listed = client.get("/v1.0/m8flow/templates?latest_only=true&search=Invoice", headers=admin_headers)
    assert listed.status_code == 200
    # Contract (TemplateListResponse): an object with results + pagination, not a bare array.
    assert listed.get_json()["pagination"] == {"count": 1, "total": 1, "pages": 1}
    results = listed.get_json()["results"]
    assert [row["id"] for row in results] == [template_id]
    assert results[0]["visibility"] == "TENANT"

    published = client.put(
        f"/v1.0/m8flow/templates/{template_id}",
        json={"is_published": True},
        headers=admin_headers,
    )
    assert published.status_code == 200, published.text
    assert published.get_json()["isPublished"] is True

    forked = client.put(
        f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn",
        data=MINIMAL_BPMN.replace(b"Process_1", b"Process_draft"),
        content_type="application/xml",
        headers=admin_headers,
    )
    assert forked.status_code == 200, forked.text
    draft_version = forked.get_json()
    assert draft_version["id"] != template_id
    assert draft_version["isPublished"] is False
    assert draft_version["version"] == "V2"

    unpublished = _create_template(client, admin_token, name="Draft Only")
    assert unpublished.status_code == 201
    unpublished_id = unpublished.get_json()["id"]
    denied_create = client.post(
        f"/v1.0/m8flow/templates/{unpublished_id}/create-process-model",
        json={"process_group_id": "finance", "display_name": "From Draft"},
        headers=admin_headers,
    )
    assert denied_create.status_code == 400
    assert denied_create.get_json()["error_code"] == "invalid_template_state"

    poc = POC_BPMN.read_bytes()
    published_source = _create_template(client, admin_token, name="Poc Source", published=True, bpmn=poc)
    assert published_source.status_code == 201, published_source.text
    source_id = published_source.get_json()["id"]
    created_pm = client.post(
        f"/v1.0/m8flow/templates/{source_id}/create-process-model",
        json={
            "process_group_id": "finance",
            "display_name": "From Template",
            "process_model_id": "from-template",
        },
        headers=admin_headers,
    )
    assert created_pm.status_code == 201, created_pm.text
    info = created_pm.get_json()["template_info"]
    assert info["source_template_id"] == source_id
    assert info["source_template_key"] == "poc-source"
    assert info["process_model_identifier"] == "finance/from-template"

    deleted = client.delete(f"/v1.0/m8flow/templates/{source_id}", headers=admin_headers)
    assert deleted.status_code == 200
    gone = client.get("/v1.0/m8flow/templates", headers=admin_headers)
    assert all(row["id"] != source_id for row in gone.get_json()["results"])
    deleted_only = client.get("/v1.0/m8flow/templates?deleted_only=true", headers=admin_headers)
    assert source_id in {row["id"] for row in deleted_only.get_json()["results"]}

    restored = client.post(f"/v1.0/m8flow/templates/{source_id}/restore", headers=admin_headers)
    assert restored.status_code == 200, restored.text
    assert restored.get_json()["isDeleted"] is False

    editor, editor_token = _login_user(
        client, db_session, username="editor", groups=["t1:editor"], tenant_id="t1"
    )
    editor_headers = _headers(editor_token)
    assert client.get("/v1.0/onboarding", headers=editor_headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=editor_headers).status_code == 200
    assert editor.username == "editor"


def test_deleted_public_templates_are_visible_only_in_their_tenant_or_to_super_admin(
    client, db_session, app, tmp_path
):
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    _admin, admin_token = _login_user(
        client, db_session, username="template-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    template_ids = []
    for name in ("Deleted Public", "Live Public"):
        created = _create_template(client, admin_token, name=name)
        assert created.status_code == 201, created.text
        template_id = created.json["id"]
        public = client.put(
            f"/v1.0/m8flow/templates/{template_id}",
            json={"visibility": "PUBLIC", "is_published": True},
            headers=_headers(admin_token),
        )
        assert public.status_code == 200, public.text
        template_ids.append(template_id)
    deleted_id, live_id = template_ids
    deleted = client.delete(f"/v1.0/m8flow/templates/{deleted_id}", headers=_headers(admin_token))
    assert deleted.status_code == 200, deleted.text

    for tenant_id in ("t2", "t1"):
        _editor, token = _login_user(
            client, db_session, username=f"template-editor-{tenant_id}",
            groups=[f"{tenant_id}:editor"], tenant_id=tenant_id,
        )
        headers = _headers(token)
        for uri in ("/v1.0/onboarding", "/v1.0/tasks"):
            assert client.get(uri, headers=headers).status_code == 200
        expected_deleted = {deleted_id} if tenant_id == "t1" else set()
        for query, expected in (
            ("include_deleted=true", expected_deleted | {live_id}),
            ("deleted_only=true", expected_deleted),
            ("", {live_id}),
        ):
            listed = client.get(f"/v1.0/m8flow/templates?{query}", headers=headers)
            assert listed.status_code == 200, listed.text
            assert {row["id"] for row in listed.json["results"]} == expected
            assert listed.json["pagination"]["count"] == len(expected)
            assert listed.json["pagination"]["total"] == len(expected)
        detail = client.get(
            f"/v1.0/m8flow/templates/{deleted_id}?include_deleted=true", headers=headers,
        )
        assert detail.status_code == (200 if tenant_id == "t1" else 404), detail.text

    _root, root_token = _login_user(
        client, db_session, username="template-root", groups=["super-admin"], tenant_id="t2",
    )
    listed = client.get("/v1.0/m8flow/templates?include_deleted=true", headers=_headers(root_token))
    assert listed.status_code == 200, listed.text
    assert {row["id"] for row in listed.json["results"]} == {deleted_id, live_id}
    assert listed.json["pagination"]["total"] == 2
    detail = client.get(
        f"/v1.0/m8flow/templates/{deleted_id}?include_deleted=true", headers=_headers(root_token),
    )
    assert detail.status_code == 200, detail.text


def test_super_admin_cannot_write_templates(client, db_session):
    _user, token = _login_user(
        client, db_session, username="root", groups=["super-admin"], tenant_id="t1"
    )
    created = _create_template(client, token, name="Admin Write")
    assert created.status_code == 403
    assert "read-only" in created.get_json()["message"].lower() or created.get_json()["error_code"] == "forbidden"


def test_collaboration_template_publishes_independent_models_and_form_only_releases(
    client, db_session, app, tmp_path, monkeypatch
):
    from m8flow_core.models.process_instance import ProcessInstanceModel

    from m8flow_backend import human_task
    from m8flow_backend.catalog import versions
    from m8flow_backend.models.process_model_version import ProcessModelState

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)
    bpmn_name = "orders.bpmn"
    source = POC_BPMN.with_name("order-fulfilment-collaboration.bpmn").read_bytes()
    source = source.replace(b'processRef="orders:Order"', b'processRef="Order"').replace(
        b'xmlns:orders=',
        b'xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" xmlns:orders=',
        1,
    ).replace(
        b'<bpmn:userTask id="ApproveOrder" name="Approve order"/>',
        b'<bpmn:userTask id="ApproveOrder" name="Approve order"><bpmn:extensionElements>'
        b'<spiffworkflow:properties>'
        b'<spiffworkflow:property name="formJsonSchemaFilename" value="approve_order-schema.json"/>'
        b'<spiffworkflow:property name="formUiSchemaFilename" value="approve_order-uischema.json"/>'
        b'</spiffworkflow:properties></bpmn:extensionElements></bpmn:userTask>',
    )
    files = {
        bpmn_name: source,
        "approve_order-schema.json": b'{"title": "Approve order", "type": "object", "properties": {}}',
        "approve_order-uischema.json": b'{"type": "VerticalLayout", "elements": []}',
    }
    archive_buffer = BytesIO()
    with ZipFile(archive_buffer, "w") as package:
        for name, content in files.items():
            package.writestr(name, content)
    archive = archive_buffer.getvalue()
    _admin, token = _login_user(
        client, db_session, username="template-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    imported = client.post(
        "/v1.0/m8flow/templates/import",
        data=archive,
        content_type="application/zip",
        headers=_headers(token, **{
            "X-Template-Key": "collaboration", "X-Template-Name": "Collaboration",
            "X-Template-Visibility": "TENANT",
        }),
    )
    assert imported.status_code == 201, imported.json
    template_id = imported.json["id"]
    assert imported.json["isPublished"] is False
    assert imported.json["visibility"] == "TENANT"
    published_template = client.put(
        f"/v1.0/m8flow/templates/{template_id}", json={"is_published": True}, headers=_headers(token)
    )
    assert published_template.status_code == 200, published_template.json
    assert client.get(
        f"/v1.0/m8flow/templates/{template_id}/files/{bpmn_name}", headers=_headers(token),
    ).data == files[bpmn_name]

    _editor, token = _login_user(
        client, db_session, username="collaboration-editor", groups=["t1:editor"], tenant_id="t1"
    )
    headers = _headers(token)
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200

    def revision(response):
        return {**headers, "If-Match": '"' + response.json["working_revision"] + '"'}

    sources, participants = {}, {}

    def start(path, key="shared-order"):
        response = client.post(
            f"{path}/start", headers=headers,
            json={"bpmn_process_id": participants[path], "collaboration_correlation_key": key},
        )
        assert response.status_code == 201, response.json
        db_session.expire_all()
        instance = db_session.get(ProcessInstanceModel, response.json["id"])
        assert instance.status == "user_input_required"
        assert instance.bpmn_process_definition.source_bpmn_xml == sources[path].decode()
        return instance

    paths, published_models, instances = [], [], []
    for model_id in ("orders", "orders-copy"):
        created = client.post(
            f"/v1.0/m8flow/templates/{template_id}/create-process-model", headers=headers,
            json={"process_group_id": "finance", "display_name": model_id, "process_model_id": model_id},
        )
        assert created.status_code == 201, created.json
        path = f"/v1.0/m8flow/process-models/finance:{model_id}"
        detail = client.get(path, headers=headers)
        assert detail.status_code == 200, detail.json
        sources[path] = client.get(f"{path}/files/{bpmn_name}", headers=headers).data
        published = client.post(f"{path}/publish", headers=revision(detail))
        assert published.status_code == 200, published.json
        assert published.json["published_version"] == 1
        detail = client.get(path, headers=headers)
        pools = detail.json["collaboration_participants"]
        assert [pool["name"] for pool in pools] == ["Order", "Fulfilment"]
        participants[path] = pools[0]["id"]
        assert client.get(f"{path}/files/{bpmn_name}", headers=headers).data == sources[path]
        paths.append(path)
        published_models.append(published)
        instances.append(start(path))
    original, copied = instances
    assert original.bpmn_process_definition_id != copied.bpmn_process_definition_id
    assert copied.bpmn_process_definition.process_model_identifier == "finance/orders-copy"
    original_definition_id = original.bpmn_process_definition_id

    path = paths[0]
    repeated = client.post(f"{path}/publish", headers=revision(published_models[0]))
    assert repeated.status_code == 200, repeated.json
    assert repeated.json["published_version"] == 1
    changed_schema = files["approve_order-schema.json"].replace(b'"Approve order"', b'"Updated approval"')
    saved = client.put(
        f"{path}/files/approve_order-schema.json", headers=revision(repeated),
        content_type="application/octet-stream", data=changed_schema,
    )
    assert saved.status_code == 200, saved.json
    assert saved.json["draft_version"] == 2
    assert start(path, "before-publish").bpmn_process_definition_id == original_definition_id
    second = client.post(f"{path}/publish", headers=revision(saved))
    assert second.status_code == 200, second.json
    assert second.json["published_version"] == 2
    latest = start(path)
    assert latest.bpmn_process_definition_id != original_definition_id
    assert latest.bpmn_version_control_identifier.endswith(":2")
    assert original.bpmn_version_control_identifier.endswith(":1")
    assert original.bpmn_process_definition.source_bpmn_xml == sources[path].decode()
    assert copied.bpmn_version_control_identifier.endswith(":1")

    def form_title(instance):
        return human_task.form_schema_for_task(
            db_session, tenant_id="t1", work_item=instance.work_items[0],
        )["schema"]["title"]

    assert form_title(original) == form_title(copied) == "Approve order"
    assert form_title(latest) == "Updated approval"
    model = db_session.get(ProcessModelState, ("t1", "finance/orders"))
    for number in (1, 2):
        release = versions.release(db_session, model, number)
        assert versions.read_file(release.contents, bpmn_name) == sources[path]


def test_super_admin_can_create_process_model_from_published_template(
    client, db_session, app, tmp_path, monkeypatch
):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)
    (tmp_path / "bpmn" / "t1" / "finance" / "process_group.json").write_text(
        '{"display_name": "Finance"}',
        encoding="utf-8",
    )

    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-sa-tpl", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    published = _create_template(client, admin_token, name="Sa Source", published=True)
    assert published.status_code == 201, published.text
    source_id = published.get_json()["id"]

    _sa, sa_token = _login_user(
        client, db_session, username="root-from-tpl", groups=["super-admin"], tenant_id="t1"
    )
    created_pm = client.post(
        f"/v1.0/m8flow/templates/{source_id}/create-process-model?tenantId=t1",
        json={
            "process_group_id": "finance",
            "display_name": "From Template SA",
            "process_model_id": "from-template-sa",
            "m8f_tenant_id": "t1",
        },
        headers=_headers(sa_token),
    )
    assert created_pm.status_code == 201, created_pm.text
    info = created_pm.get_json()["template_info"]
    assert info["source_template_id"] == source_id
    assert info["process_model_identifier"] == "finance/from-template-sa"
    assert created_pm.json["process_model"]["draft_version"] == 1
    model = client.get(
        "/v1.0/m8flow/process-models/finance:from-template-sa?tenantId=t1", headers=_headers(sa_token),
    )
    assert model.status_code == 200
    assert [entry["name"] for entry in model.json["files"]] == ["diagram.bpmn"]

    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    missing_tenant = client.post(
        f"/v1.0/m8flow/templates/{source_id}/create-process-model",
        json={
            "process_group_id": "finance",
            "display_name": "No Tenant",
            "process_model_id": "no-tenant",
        },
        headers=_headers(sa_token),
    )
    assert missing_tenant.status_code == 400
    assert missing_tenant.get_json()["error_code"] == "tenant_required"


def test_create_process_model_with_template_file_missing_from_storage(
    client, db_session, app, tmp_path, monkeypatch
):
    """a template file missing from storage fails with an actionable
    message and leaves nothing on disk, so a retry with the same id works."""
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)

    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-missing", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    published = _create_template(client, admin_token, name="Missing File Source", published=True)
    assert published.status_code == 201, published.text
    source_id = published.get_json()["id"]
    stored = next((tmp_path / "templates").rglob("diagram.bpmn"))
    stored_bytes = stored.read_bytes()
    stored.unlink()

    body = {"process_group_id": "finance", "display_name": "Missing", "process_model_id": "missing"}
    url = f"/v1.0/m8flow/templates/{source_id}/create-process-model"
    failed = client.post(url, json=body, headers=_headers(admin_token))
    assert failed.status_code == 500
    error = failed.get_json()
    assert error["error_code"] == "file_copy_failed"
    assert "diagram.bpmn" in error["message"]
    assert "re-import" in error["message"].lower()
    assert not (tmp_path / "bpmn" / "t1" / "finance" / "missing").exists()

    stored.write_bytes(stored_bytes)
    retried = client.post(url, json=body, headers=_headers(admin_token))
    assert retried.status_code == 201, retried.text


def test_reuses_deleted_legacy_model_id_from_template(client, db_session, app, tmp_path, monkeypatch):
    from sqlalchemy import select

    from m8flow_backend.catalog import versions
    from m8flow_backend.models.process_model_template import ProcessModelTemplateModel

    root = tmp_path / "bpmn"
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(root))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    model_id = "finance/reused"
    folder = root / "t1" / model_id
    folder.mkdir(parents=True)
    legacy_file = folder / "legacy.bpmn"
    legacy_file.write_bytes(MINIMAL_BPMN)
    occupied = root / "t1" / "finance" / "occupied"
    occupied.mkdir()
    (occupied / "process_group.json").write_text("{}", encoding="utf-8")
    user, token = _login_user(
        client, db_session, username="template-recreator", groups=["t1:tenant-admin"], tenant_id="t1",
    )
    old_template = _create_template(client, token, name="Original", published=True)
    new_template = _create_template(client, token, name="Replacement", published=True)
    assert old_template.status_code == new_template.status_code == 201
    old_info = old_template.json
    new_id = new_template.json["id"]
    model = versions.import_legacy(db_session, "t1", model_id)
    old_generation, old_revision = model.generation, model.working_revision
    db_session.add(ProcessModelTemplateModel(
        m8f_tenant_id="t1", process_model_identifier=model_id, created_by=user.username,
        source_template_id=old_info["id"], source_template_key=old_info["templateKey"],
        source_template_version=old_info["version"], source_template_name="Original",
    ))
    db_session.commit()

    def create_target(leaf):
        return client.post(
            f"/v1.0/m8flow/templates/{new_id}/create-process-model", headers=_headers(token),
            json={"process_group_id": "finance", "process_model_id": leaf, "display_name": "Replacement"},
        )

    live = create_target("reused")
    assert (live.status_code, live.json["error_code"]) == (409, "process_model_exists")
    collision = create_target("occupied")
    assert (collision.status_code, collision.json["error_code"]) == (409, "process_group_exists")
    assert client.delete("/v1.0/m8flow/process-models/finance:reused", headers=_headers(token)).status_code == 200
    assert legacy_file.read_bytes() == MINIMAL_BPMN

    recreated = create_target("reused")
    assert recreated.status_code == 201, recreated.json
    assert recreated.json["process_model"]["draft_version"] == 1
    assert recreated.json["process_model"]["published_version"] is None
    assert recreated.json["template_info"]["source_template_id"] == new_id
    model = versions.write_state(db_session, "t1", model_id)
    assert model.generation != old_generation
    assert model.working_revision != old_revision
    assert set(model.working["files"]) == {"diagram.bpmn"}
    provenance_query = select(ProcessModelTemplateModel).filter_by(
        m8f_tenant_id="t1", process_model_identifier=model_id,
    )
    provenance, = db_session.scalars(provenance_query)
    assert provenance.source_template_id == new_id
    assert versions.release_by_reference(db_session, "t1", model_id, f"{old_generation}:1") is not None

    assert client.delete("/v1.0/m8flow/process-models/finance:reused", headers=_headers(token)).status_code == 200
    plain = client.post(
        "/v1.0/m8flow/process-models", headers=_headers(token), json={"group_id": "finance", "id": "reused"},
    )
    assert plain.status_code == 201, plain.json
    assert db_session.scalars(provenance_query).all() == []


def test_template_headers_decode_percent_encoded_non_ascii():
    from flask import Flask, request

    from m8flow_backend.routes.templates_controller import _metadata_from_headers

    headers = {
        "X-Template-Header-Encoding": "percent",
        "X-Template-Key": "cafe",
        "X-Template-Name": "Caf%C3%A9%20flow",
        "X-Template-Description": "Aprobaci%C3%B3n%20%E2%80%94%20%E2%9C%93",
    }
    with Flask(__name__).test_request_context(headers=headers):
        assert request.headers["X-Template-Name"] == "Caf%C3%A9%20flow"
        metadata = _metadata_from_headers()
    assert metadata["name"] == "Café flow"
    assert metadata["description"] == "Aprobación — ✓"
    assert metadata["visibility"] == "PRIVATE"


def test_template_headers_are_literal_without_encoding_marker():
    from flask import Flask

    from m8flow_backend.routes.templates_controller import _metadata_from_headers

    with Flask(__name__).test_request_context(headers={"X-Template-Name": "100%25 done"}):
        assert _metadata_from_headers()["name"] == "100%25 done"


def _template_storage(app, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)


def test_template_routes_deny_roles_without_template_grants(client, db_session, app, tmp_path, monkeypatch):
    """Calling the API directly must not bypass the role grants the UI follows."""
    _template_storage(app, tmp_path, monkeypatch)
    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-708", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    created = _create_template(client, admin_token, name="Rbac Source", published=True)
    assert created.status_code == 201, created.text
    template_id = created.get_json()["id"]

    for role in ("viewer", "integrator", "submitter"):
        _user, token = _login_user(
            client, db_session, username=f"{role}-708", groups=[f"t1:{role}"], tenant_id="t1"
        )
        headers = _headers(token)
        assert _create_template(client, token, name=f"{role} write").status_code == 403, role
        imported = client.post(
            "/v1.0/m8flow/templates/import", data=b"PK", content_type="application/zip", headers=headers
        )
        assert imported.status_code == 403, role
        saved = client.put(
            f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn",
            data=MINIMAL_BPMN,
            content_type="application/xml",
            headers=headers,
        )
        assert saved.status_code == 403, role
        from_template = client.post(
            f"/v1.0/m8flow/templates/{template_id}/create-process-model",
            json={"process_group_id": "finance", "display_name": f"{role} model"},
            headers=headers,
        )
        assert from_template.status_code == 403, role
        assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=headers).status_code == 403, role

        listed = client.get("/v1.0/m8flow/templates", headers=headers)
        reads = [
            listed,
            client.get(f"/v1.0/m8flow/templates/{template_id}", headers=headers),
            client.get(f"/v1.0/m8flow/templates/{template_id}/export", headers=headers),
            client.get(f"/v1.0/m8flow/templates/{template_id}/bpmn", headers=headers),
            client.get(f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn", headers=headers),
        ]
        expected_read = 200 if role == "viewer" else 403
        assert [r.status_code for r in reads] == [expected_read] * len(reads), role

    assert list((tmp_path / "bpmn" / "t1" / "finance").iterdir()) == []
    still_one = client.get("/v1.0/m8flow/templates", headers=_headers(admin_token))
    assert [row["id"] for row in still_one.get_json()["results"]] == [template_id]


def test_editor_cannot_reach_or_delete_tenant_admin_templates(client, db_session, app, tmp_path, monkeypatch):
    """The editor group fallback must not make editors template admins."""
    _template_storage(app, tmp_path, monkeypatch)
    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-708e", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    private = _create_template(client, admin_token, name="Admin Private", visibility="PRIVATE").get_json()["id"]
    published = _create_template(client, admin_token, name="Admin Published", published=True).get_json()["id"]
    draft = _create_template(client, admin_token, name="Admin Draft").get_json()["id"]

    # Second organization first, so the editor is a multi-org user acting in t1.
    _login_user(client, db_session, username="editor-708", groups=["t2:editor"], tenant_id="t2")
    _editor, token = _login_user(client, db_session, username="editor-708", groups=["t1:editor"], tenant_id="t1")
    headers = _headers(token)
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200

    listed = client.get("/v1.0/m8flow/templates", headers=headers)
    assert listed.status_code == 200
    assert private not in {row["id"] for row in listed.get_json()["results"]}
    assert client.get(f"/v1.0/m8flow/templates/{private}", headers=headers).status_code == 404
    assert client.put(
        f"/v1.0/m8flow/templates/{private}", json={"is_published": True}, headers=headers
    ).status_code == 404
    assert client.delete(f"/v1.0/m8flow/templates/{published}", headers=headers).status_code == 403
    assert client.delete(f"/v1.0/m8flow/templates/{draft}", headers=headers).status_code == 403

    own = _create_template(client, token, name="Editor Own")
    assert own.status_code == 201, own.text
    assert client.delete(f"/v1.0/m8flow/templates/{own.get_json()['id']}", headers=headers).status_code == 200


def test_editor_cannot_change_files_of_another_tenants_public_template(
    client, db_session, app, tmp_path, monkeypatch
):
    """File writes need edit rights, not just visibility."""
    _template_storage(app, tmp_path, monkeypatch)
    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-708p", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    created = _create_template(client, admin_token, name="Shared Public", published=True, visibility="PUBLIC")
    template_id = created.get_json()["id"]

    _editor, token = _login_user(client, db_session, username="editor-708p", groups=["t2:editor"], tenant_id="t2")
    headers = _headers(token)
    assert client.get(f"/v1.0/m8flow/templates/{template_id}", headers=headers).status_code == 200
    saved = client.put(
        f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn",
        data=MINIMAL_BPMN,
        content_type="application/xml",
        headers=headers,
    )
    assert saved.status_code == 403
    removed = client.delete(f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn", headers=headers)
    assert removed.status_code == 403


def test_super_admin_cannot_restore_deleted_template(client, db_session, app, tmp_path, monkeypatch):
    """Restore is a write, and super-admin is read-only for templates."""
    _template_storage(app, tmp_path, monkeypatch)
    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-708r", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    template_id = _create_template(client, admin_token, name="Restore Me", published=True).get_json()["id"]
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=_headers(admin_token)).status_code == 200

    _sa, sa_token = _login_user(client, db_session, username="root-708r", groups=["super-admin"], tenant_id="t1")
    denied = client.post(f"/v1.0/m8flow/templates/{template_id}/restore?tenantId=t1", headers=_headers(sa_token))
    assert denied.status_code == 403
    assert denied.get_json()["error_code"] == "forbidden"
    no_tenant = client.post(f"/v1.0/m8flow/templates/{template_id}/restore", headers=_headers(sa_token))
    assert no_tenant.status_code == 403

    restored = client.post(f"/v1.0/m8flow/templates/{template_id}/restore", headers=_headers(admin_token))
    assert restored.status_code == 200, restored.text
    assert restored.get_json()["isDeleted"] is False


def test_private_template_is_managed_by_creator_and_tenant_admin(client, db_session, app, tmp_path, monkeypatch):
    """A private template is visible to and managed by its creator and the tenant-admin only."""
    _template_storage(app, tmp_path, monkeypatch)
    _owner, owner_token = _login_user(client, db_session, username="editor-712", groups=["t1:editor"], tenant_id="t1")
    template_id = _create_template(
        client, owner_token, name="Owner Private", published=True, visibility="PRIVATE"
    ).get_json()["id"]

    _other, other_token = _login_user(client, db_session, username="editor-712b", groups=["t1:editor"], tenant_id="t1")
    other = _headers(other_token)
    listed = client.get("/v1.0/m8flow/templates", headers=other)
    assert template_id not in {row["id"] for row in listed.get_json()["results"]}
    assert listed.get_json()["pagination"]["total"] == 0
    for response in (
        client.get(f"/v1.0/m8flow/templates/{template_id}", headers=other),
        client.get(f"/v1.0/m8flow/templates/{template_id}/export", headers=other),
        client.get(f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn", headers=other),
        client.post(
            f"/v1.0/m8flow/templates/{template_id}/create-process-model",
            json={"process_group_id": "finance", "display_name": "Stolen"},
            headers=other,
        ),
        client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=other),
    ):
        assert response.status_code == 404, response.text

    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-712", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    assert client.get(f"/v1.0/m8flow/templates/{template_id}", headers=_headers(admin_token)).status_code == 200

    owner = _headers(owner_token)
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=owner).status_code == 200
    restored = client.post(f"/v1.0/m8flow/templates/{template_id}/restore", headers=owner)
    assert restored.status_code == 200, restored.text
    assert restored.get_json()["isDeleted"] is False
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=_headers(admin_token)).status_code == 200


def test_creator_cannot_delete_or_restore_own_non_private_published_template(
    client, db_session, app, tmp_path, monkeypatch
):
    """Only private templates are managed by their creator; tenant-wide published ones stay admin-only."""
    _template_storage(app, tmp_path, monkeypatch)
    _owner, owner_token = _login_user(client, db_session, username="editor-712t", groups=["t1:editor"], tenant_id="t1")
    template_id = _create_template(client, owner_token, name="Owner Tenant", published=True).get_json()["id"]
    owner = _headers(owner_token)
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=owner).status_code == 403

    _admin, admin_token = _login_user(
        client, db_session, username="tenant-admin-712t", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=_headers(admin_token)).status_code == 200
    assert client.post(f"/v1.0/m8flow/templates/{template_id}/restore", headers=owner).status_code == 403


def test_tenant_admin_cannot_delete_or_restore_another_tenants_public_template(
    client, db_session, app, tmp_path, monkeypatch
):
    """Template admin writes are scoped to the template's own tenant, not just its visibility."""
    _template_storage(app, tmp_path, monkeypatch)
    _owner_admin, owner_token = _login_user(
        client, db_session, username="tenant-admin-708x1", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    published = _create_template(
        client, owner_token, name="Shared Published", published=True, visibility="PUBLIC"
    ).get_json()["id"]
    draft = _create_template(client, owner_token, name="Shared Draft", visibility="PUBLIC").get_json()["id"]

    _other_admin, other_token = _login_user(
        client, db_session, username="tenant-admin-708x2", groups=["t2:tenant-admin"], tenant_id="t2"
    )
    other = _headers(other_token)
    assert client.get(f"/v1.0/m8flow/templates/{published}", headers=other).status_code == 200
    assert client.delete(f"/v1.0/m8flow/templates/{published}", headers=other).status_code == 403
    assert client.delete(f"/v1.0/m8flow/templates/{draft}", headers=other).status_code == 403

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    assert client.delete(f"/v1.0/m8flow/templates/{published}", headers=_headers(owner_token)).status_code == 200
    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    # Once deleted, the template is hidden outside its tenant.
    assert client.post(f"/v1.0/m8flow/templates/{published}/restore", headers=other).status_code == 404

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    owner = _headers(owner_token)
    assert client.post(f"/v1.0/m8flow/templates/{published}/restore", headers=owner).status_code == 200
    assert client.delete(f"/v1.0/m8flow/templates/{draft}", headers=owner).status_code == 200


def test_deleted_public_template_is_hidden_from_other_tenants(client, db_session, app, tmp_path, monkeypatch):
    """Once deleted, a PUBLIC template is visible only inside its own tenant (for restore)."""
    _template_storage(app, tmp_path, monkeypatch)
    _owner, owner_token = _login_user(
        client, db_session, username="tenant-admin-del1", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    owner = _headers(owner_token)
    template_id = _create_template(
        client, owner_token, name="Deleted Public", published=True, visibility="PUBLIC"
    ).get_json()["id"]
    assert client.delete(f"/v1.0/m8flow/templates/{template_id}", headers=owner).status_code == 200
    live_id = _create_template(
        client, owner_token, name="Live Public", published=True, visibility="PUBLIC"
    ).get_json()["id"]

    _other, other_token = _login_user(
        client, db_session, username="editor-del2", groups=["t2:editor"], tenant_id="t2"
    )
    other = _headers(other_token)
    file_url = f"/v1.0/m8flow/templates/{template_id}/files/diagram.bpmn"
    assert client.get(file_url, headers=other).status_code == 404
    assert client.get(f"/v1.0/m8flow/templates/{template_id}?include_deleted=true", headers=other).status_code == 404
    listed = client.get("/v1.0/m8flow/templates?deleted_only=true", headers=other).get_json()
    assert template_id not in [t["id"] for t in listed["results"]]
    listed_ids = [
        t["id"] for t in client.get("/v1.0/m8flow/templates?include_deleted=true", headers=other).get_json()["results"]
    ]
    assert template_id not in listed_ids
    assert live_id in listed_ids

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    assert client.get(file_url, headers=owner).status_code == 200
    listed = client.get("/v1.0/m8flow/templates?deleted_only=true", headers=owner).get_json()
    assert template_id in [t["id"] for t in listed["results"]]


def test_creator_cannot_delete_own_public_draft_from_another_tenant(client, db_session, app, tmp_path, monkeypatch):
    """A multi-org creator can delete their draft only while acting in the template's tenant."""
    _template_storage(app, tmp_path, monkeypatch)
    _login_user(client, db_session, username="editor-multi", groups=["t2:editor"], tenant_id="t2")
    _creator, token = _login_user(client, db_session, username="editor-multi", groups=["t1:editor"], tenant_id="t1")
    headers = _headers(token)
    draft = _create_template(client, token, name="Multi Org Draft", visibility="PUBLIC").get_json()["id"]

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    assert client.get(f"/v1.0/m8flow/templates/{draft}", headers=headers).status_code == 200
    assert client.delete(f"/v1.0/m8flow/templates/{draft}", headers=headers).status_code == 403

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    assert client.delete(f"/v1.0/m8flow/templates/{draft}", headers=headers).status_code == 200


def test_creator_cannot_manage_own_private_template_from_another_tenant(
    client, db_session, app, tmp_path, monkeypatch
):
    """A private template is hidden outside its tenant, even from its multi-org creator, and stays unchanged."""
    from m8flow_backend.models.template import TemplateModel

    _template_storage(app, tmp_path, monkeypatch)
    _login_user(client, db_session, username="editor-multi-p", groups=["t2:editor"], tenant_id="t2")
    _creator, token = _login_user(client, db_session, username="editor-multi-p", groups=["t1:editor"], tenant_id="t1")
    headers = _headers(token)
    published = _create_template(
        client, token, name="Multi Private", published=True, visibility="PRIVATE"
    ).get_json()["id"]
    deleted = _create_template(
        client, token, name="Multi Private Deleted", published=True, visibility="PRIVATE"
    ).get_json()["id"]
    assert client.delete(f"/v1.0/m8flow/templates/{deleted}", headers=headers).status_code == 200

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t2")
    assert client.delete(f"/v1.0/m8flow/templates/{published}", headers=headers).status_code == 404
    assert client.post(f"/v1.0/m8flow/templates/{deleted}/restore", headers=headers).status_code == 404

    db_session.expire_all()
    assert db_session.get(TemplateModel, published).is_deleted is False
    assert db_session.get(TemplateModel, deleted).is_deleted is True


@pytest.fixture
def compensation_files():
    fixture_dir = Path(__file__).resolve().parents[3] / "fixtures/compensation_event_subprocess"
    return {path.name: path.read_bytes() for path in fixture_dir.iterdir()}


def _create_compensation_model(client, db_session, app, tmp_path, monkeypatch, files):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)
    archive_buffer = BytesIO()
    with ZipFile(archive_buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    _admin, admin_token = _login_user(
        client, db_session, username="template-admin", groups=["t1:tenant-admin"], tenant_id="t1"
    )
    imported = client.post(
        "/v1.0/m8flow/templates/import", data=archive_buffer.getvalue(), content_type="application/zip",
        headers=_headers(admin_token, **{
            "X-Template-Key": "inline-compensation", "X-Template-Name": "Inline compensation",
            "X-Template-Visibility": "TENANT",
        }),
    )
    assert imported.status_code == 201, imported.json
    template_id = imported.json["id"]
    published_template = client.put(
        f"/v1.0/m8flow/templates/{template_id}", json={"is_published": True}, headers=_headers(admin_token)
    )
    assert published_template.status_code == 200, published_template.json
    _editor, editor_token = _login_user(
        client, db_session, username="compensation-editor", groups=["t1:editor"], tenant_id="t1"
    )
    headers = _headers(editor_token)
    assert client.get("/v1.0/onboarding", headers=headers).status_code == 200
    assert client.get("/v1.0/tasks", headers=headers).status_code == 200
    created = client.post(
        f"/v1.0/m8flow/templates/{template_id}/create-process-model", headers=headers,
        json={"process_group_id": "finance", "display_name": "Payment undo", "process_model_id": "payment-undo"},
    )
    assert created.status_code == 201, created.json
    return "/v1.0/m8flow/process-models/finance:payment-undo", headers


@pytest.mark.parametrize(
    ("keep", "extra_definition"),
    [
        pytest.param(
            "Yes",
            b"<bpmn:timerEventDefinition><bpmn:timeDuration>PT1M</bpmn:timeDuration>"
            b"</bpmn:timerEventDefinition>",
            id="timer-then-keep",
        ),
        pytest.param("No", b'<bpmn:signalEventDefinition signalRef="extra"/>', id="signal-then-undo"),
    ],
)
def test_compensation_template_save_publish_and_execute(
    client, db_session, app, tmp_path, monkeypatch, compensation_files, keep, extra_definition
):
    from defusedxml import ElementTree
    from m8flow_core import api
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.services.compensation_runtime import coordinator
    from m8flow_core.services.workflow_engine import _restore_workflow

    from m8flow_backend import human_task

    files = compensation_files
    bpmn_name = COMPENSATION_BPMN
    api.validate_compensation_bpmn(files[bpmn_name])
    path, headers = _create_compensation_model(client, db_session, app, tmp_path, monkeypatch, files)
    detail = client.get(path, headers=headers)
    assert detail.status_code == 200, detail.json
    assert {entry["name"] for entry in detail.json["files"]} == set(files)
    # Template copies update the root process ID and its diagram reference.
    # Preserve the handler IDs, contents, and form references.
    copied_source = client.get(f"{path}/files/{bpmn_name}", headers=headers).data
    namespace = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
    old_id = ElementTree.fromstring(files[bpmn_name]).find(namespace + "process").get("id")
    new_id = ElementTree.fromstring(copied_source).find(namespace + "process").get("id")
    assert old_id != new_id
    expected_source = files[bpmn_name].replace(f'id="{old_id}"'.encode(), f'id="{new_id}"'.encode(), 1)
    expected_source = expected_source.replace(f'bpmnElement="{old_id}"'.encode(), f'bpmnElement="{new_id}"'.encode())
    assert copied_source == expected_source
    files[bpmn_name] = copied_source
    for name, content in files.items():
        assert client.get(f"{path}/files/{name}", headers=headers).data == content
    file_headers = {**headers, "If-Match": '"' + detail.json["working_revision"] + '"'}
    start_event = b'<bpmn:startEvent id="Evt_start">'
    mixed_source = copied_source.replace(start_event, start_event + extra_definition, 1)
    refused = client.put(
        f"{path}/files/{bpmn_name}", data=mixed_source, content_type="application/octet-stream",
        headers=file_headers,
    )
    assert refused.status_code == 400, refused.json
    assert refused.json["error_code"] == "unsupported_bpmn"
    assert refused.json["message"] == (
        "Compensation event subprocess start event 'Evt_start' "
        "must have exactly one event definition, which must be compensation"
    )

    saved = client.put(
        f"{path}/files/{bpmn_name}", data=files[bpmn_name], content_type="application/octet-stream",
        headers=file_headers,
    )
    assert saved.status_code == 200, saved.json
    published = client.post(
        f"{path}/publish", headers={**headers, "If-Match": '"' + saved.json["working_revision"] + '"'},
    )
    assert published.status_code == 200, published.json
    started = client.post(f"{path}/start", headers=headers, json={})
    assert started.status_code == 201, started.json
    db_session.expire_all()
    instance = db_session.get(ProcessInstanceModel, started.json["id"])
    item = next(work_item for work_item in instance.work_items if not work_item.completed)
    schema = human_task.form_schema_for_task(db_session, tenant_id="t1", work_item=item)
    assert schema["schema"]["properties"]["keep_order"]["enum"] == ["Yes", "No"]
    task_id = item.id
    claimed = client.put(f"/v1.0/tasks/{task_id}/claim", headers=headers)
    assert claimed.status_code == 200, claimed.json
    completed = client.post(
        f"/v1.0/tasks/{task_id}/complete", headers=headers, json={"keep_order": keep},
    )
    assert completed.status_code == 200, completed.json
    db_session.expire_all()
    instance = db_session.get(ProcessInstanceModel, started.json["id"])
    assert instance.status == "complete"
    assert instance.bpmn_process_definition.source_bpmn_xml == files[bpmn_name].decode()
    comp = coordinator(_restore_workflow(instance.workflow_state_json))
    assert comp.workflow.data["undo_log"] == []
    if keep == "No":
        [handler] = comp.handlers.values()
        assert handler.data["undo_log"] == ["Void receipt", "Refund card"]
        assert handler.data["voided_receipt"] is True
        assert handler.data["refunded_card"] is True
        assert "voided_receipt" not in comp.workflow.data
        assert "refunded_card" not in comp.workflow.data
    else:
        assert not comp.handlers
    assert client.get("/v1.0/tasks", headers=headers).json == []
    for name, content in files.items():
        assert client.get(f"{path}/files/{name}", headers=headers).data == content


@pytest.mark.parametrize("interrupting", [True, False], ids=["cancelled", "unfinished"])
def test_compensation_throw_skips_incomplete_payment_subprocess(
    client, db_session, app, tmp_path, monkeypatch, compensation_files, interrupting
):
    from m8flow_core.models.compensation import CompensationRecordModel
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.services.compensation_runtime import coordinator
    from m8flow_core.services.workflow_engine import _restore_workflow
    from sqlalchemy import select

    from m8flow_backend import workflow

    timer_at = datetime(2099, 1, 1, tzinfo=UTC)
    cancel_activity = str(interrupting).lower()
    compensation_files[COMPENSATION_BPMN] = (
        compensation_files[COMPENSATION_BPMN]
        .replace(
            b'<bpmn:endEvent id="Sub_end" />',
            b'<bpmn:userTask id="Hold_payment" name="Hold payment" />'
            b'<bpmn:endEvent id="Sub_end" />'
            b'<bpmn:sequenceFlow id="Hold_to_end" sourceRef="Hold_payment" targetRef="Sub_end" />',
        )
        .replace(b'sourceRef="Sub_receipt" targetRef="Sub_end"', b'sourceRef="Sub_receipt" targetRef="Hold_payment"')
        .replace(
            b'<bpmn:userTask id="Task_confirm"',
            (
                f'<bpmn:boundaryEvent id="Payment_timeout" attachedToRef="Sub_payment" '
                f'cancelActivity="{cancel_activity}"><bpmn:timerEventDefinition>'
                f'<bpmn:timeDate>{timer_at:%Y-%m-%dT%H:%M:%S}Z</bpmn:timeDate>'
                '</bpmn:timerEventDefinition></bpmn:boundaryEvent>'
                '<bpmn:sequenceFlow id="Timeout_to_compensate" sourceRef="Payment_timeout" targetRef="Throw_comp" />'
                '<bpmn:userTask id="Task_confirm"'
            ).encode(),
        )
    )
    path, headers = _create_compensation_model(client, db_session, app, tmp_path, monkeypatch, compensation_files)
    detail = client.get(path, headers=headers)
    assert detail.status_code == 200, detail.json
    published = client.post(
        f"{path}/publish", headers={**headers, "If-Match": '"' + detail.json["working_revision"] + '"'},
    )
    assert published.status_code == 200, published.json
    started = client.post(f"{path}/start", headers=headers, json={})
    assert started.status_code == 201, started.json
    instance_id = started.json["id"]
    db_session.expire_all()
    instance = db_session.get(ProcessInstanceModel, instance_id)
    assert [item.task_title for item in instance.work_items if not item.completed] == ["Hold payment"]
    assert workflow.run_due(db_session, tenant_id="t1", now=timer_at + timedelta(seconds=1)) == 1
    db_session.expire_all()

    instance = db_session.get(ProcessInstanceModel, instance_id)
    comp = coordinator(_restore_workflow(instance.workflow_state_json))
    [run] = comp.state["runs"].values()
    assert run["status"] == "completed"
    assert run["records"] == []
    assert not comp.handlers
    assert db_session.scalars(
        select(CompensationRecordModel).where(CompensationRecordModel.process_instance_id == instance_id)
    ).all() == []
    assert [item.task_title for item in instance.work_items if not item.completed] == (
        [] if interrupting else ["Hold payment"]
    )


def test_signal_start_samples_through_template_import_and_scheduler(
    client, db_session, app, tmp_path, monkeypatch,
):
    from collections import Counter

    from m8flow_core import api

    from m8flow_backend.scheduler import poll_due_task

    if not hasattr(api, "reconcile_signal_start_definitions"):
        pytest.skip("requires the core release with Parallel Multiple Signal Starts")

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "bpmn"))
    app.config["M8FLOW_TEMPLATES_STORAGE_DIR"] = str(tmp_path / "templates")
    (tmp_path / "bpmn" / "t1" / "finance").mkdir(parents=True)
    _admin, token = _login_user(
        client, db_session, username="signal-admin", groups=["t1:tenant-admin"], tenant_id="t1",
    )
    admin_headers = _headers(token)
    sample_dir = Path(__file__).resolve().parents[5] / "docs" / "examples" / "signal-starts"
    templates = {}
    for source in sorted(sample_dir.glob("*.bpmn")):
        archive = BytesIO()
        with ZipFile(archive, "w") as bundle:
            bundle.writestr(source.name, source.read_bytes())
        result = client.post(
            "/v1.0/m8flow/templates/import", data=archive.getvalue(), content_type="application/zip",
            headers={
                **admin_headers, "X-Template-Key": source.stem, "X-Template-Name": source.stem,
                "X-Template-Visibility": "TENANT",
            },
        )
        assert result.status_code == 201, result.json
        template_id = result.json["id"]
        published = client.put(
            f"/v1.0/m8flow/templates/{template_id}", headers=admin_headers, json={"is_published": True},
        )
        assert published.status_code == 200, published.json
        templates[source.stem] = template_id
    assert len(templates) == 5

    _editor, token = _login_user(
        client, db_session, username="signal-editor", groups=["t1:editor"], tenant_id="t1",
    )
    headers = _headers(token)
    base_path = "/v1.0/m8flow/process-models/finance:"

    def revision(response):
        return {**headers, "If-Match": '"' + response.json["working_revision"] + '"'}

    for model_id, template_key in {
        **{name: name for name in templates},
        "receive-a-copy": "receive-signal-a",
        "receive-a-draft": "receive-signal-a",
    }.items():
        created = client.post(
            f"/v1.0/m8flow/templates/{templates[template_key]}/create-process-model", headers=headers,
            json={"process_group_id": "finance", "display_name": model_id, "process_model_id": model_id},
        )
        assert created.status_code == 201, created.json
        path = base_path + model_id
        detail = client.get(path, headers=headers)
        assert detail.json["manual_start_available"] is False
        if model_id.endswith("-draft"):
            continue
        deployed = client.post(f"{path}/publish", headers=revision(detail))
        assert deployed.status_code == 200, deployed.json
        detail = client.get(path, headers=headers)
        assert detail.json["manual_start_available"] is model_id.startswith("send-")
        if not model_id.startswith("send-"):
            denied = client.post(f"{path}/start", headers=headers, json={})
            assert denied.status_code == 409, denied.json
            assert denied.json["error_code"] == "process_model_signal_start_required"

    def throw(sender, *, poll=True):
        path = f"{base_path}send-signal-{sender}"
        response = client.post(f"{path}/start", headers=headers, json={})
        assert response.status_code == 201, response.json
        if poll:
            assert poll_due_task.apply().get() >= 1
            assert poll_due_task.apply().get() == 0

    def counts():
        response = client.get("/v1.0/m8flow/process-instances?per_page=100", headers=admin_headers)
        assert response.status_code == 200, response.json
        return Counter(row["process_model_identifier"] for row in response.json["results"])

    receivers = ("receive-signal-a", "receive-a-copy", "receive-either-signal", "receive-both-signals", "receive-a-draft")
    for sender, expected in (
        ("a", (1, 1, 1, 0, 0)),
        ("a", (2, 2, 2, 0, 0)),
        ("b", (2, 2, 3, 1, 0)),
        ("b", (2, 2, 4, 1, 0)),
        ("a", (3, 3, 5, 2, 0)),
    ):
        throw(sender)
        actual = counts()
        assert tuple(actual[f"finance/{model_id}"] for model_id in receivers) == expected

    parallel_path = base_path + "receive-both-signals"
    throw("a")
    throw("b", poll=False)
    detail = client.get(parallel_path, headers=headers)
    paused = client.put(parallel_path, headers=revision(detail), json={"status": "paused"})
    assert paused.status_code == 200, paused.json
    resumed = client.put(parallel_path, headers=revision(paused), json={"status": "published"})
    assert resumed.status_code == 200, resumed.json
    assert poll_due_task.apply().get() >= 1
    assert counts()["finance/receive-both-signals"] == 3
    throw("b")
    assert counts()["finance/receive-both-signals"] == 3
    throw("a")
    assert counts()["finance/receive-both-signals"] == 4

    # A draft edit leaves the active release's progress intact, but deploying
    # the replacement starts a new cycle even when the signal names match.
    throw("a")
    detail = client.get(parallel_path, headers=headers)
    file_path = f"{parallel_path}/files/receive-both-signals.bpmn"
    source = client.get(file_path, headers=headers)
    assert source.status_code == 200, source.json
    saved = client.put(
        file_path, headers=revision(detail), content_type="application/octet-stream",
        data=source.data.replace(b'name="Complete"', b'name="Complete new release"'),
    )
    assert saved.status_code == 200, saved.json
    assert saved.json["has_unpublished_changes"] is True
    throw("b")
    assert counts()["finance/receive-both-signals"] == 5
    throw("a")
    replaced = client.post(f"{parallel_path}/publish", headers=revision(saved))
    assert replaced.status_code == 200, replaced.json
    throw("b")
    assert counts()["finance/receive-both-signals"] == 5
    throw("a")
    assert counts()["finance/receive-both-signals"] == 6


def test_backfill_deploys_existing_published_signal_receiver(db_session):
    from sqlalchemy import select

    from m8flow_core import api
    from m8flow_core.models.signals import SignalSubscriptionModel

    from m8flow_backend import workflow
    from m8flow_backend.catalog import versions

    if not hasattr(api, "reconcile_signal_start_definitions"):
        pytest.skip("requires the core release with Parallel Multiple Signal Starts")

    ensure_tenant(db_session, tenant_id="t1", slug="t1", name="t1")
    sample = Path(__file__).resolve().parents[5] / "docs/examples/signal-starts/receive-both-signals.bpmn"
    contents = versions.snapshot({sample.name: sample.read_bytes()}, primary=sample.name)
    for model_id, status in (("finance/enabled", "published"), ("finance/draft", "draft")):
        versions.initialize(
            db_session, "t1", model_id, contents, status=status, display_name=model_id, description="",
        )

    workflow.backfill_signal_starts(db_session, tenant_id="t1")
    workflow.backfill_signal_starts(db_session, tenant_id="t1")
    starts = list(db_session.scalars(select(SignalSubscriptionModel).where(
        SignalSubscriptionModel.m8f_tenant_id == "t1", SignalSubscriptionModel.active.is_(True),
    )))
    assert len(starts) == 2
    assert {row.process_model_identifier for row in starts} == {"finance/enabled"}
    assert {row.signal_name for row in starts} == {"New customer", "Customer profile ready"}


def _signal_receiver_contents(**extra_files):
    from m8flow_backend.catalog import versions

    sample = Path(__file__).resolve().parents[5] / "docs/examples/signal-starts/receive-signal-a.bpmn"
    return versions.snapshot({"a-receiver.bpmn": sample.read_bytes(), **extra_files}, primary="a-receiver.bpmn")


def test_backfill_skips_a_model_core_rejects(db_session, caplog):
    """One invalid model stopped the upgrade, and with it the whole backend."""
    from sqlalchemy import select

    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel
    from m8flow_core.models.signals import SignalSubscriptionModel

    from m8flow_backend import workflow
    from m8flow_backend.catalog import versions

    ensure_tenant(db_session, tenant_id="t1", slug="t1", name="t1")
    # Its first file is valid, so the import fails only after that one is stored.
    service_task_without_operator = _signal_receiver_contents(**{"b-broken.bpmn": b"""
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="urn:test">
  <process id="broken" isExecutable="true">
    <startEvent id="begin"><signalEventDefinition signalRef="sig" /></startEvent>
    <sequenceFlow id="f1" sourceRef="begin" targetRef="work" />
    <serviceTask id="work" name="Service Task" />
    <sequenceFlow id="f2" sourceRef="work" targetRef="finish" />
    <endEvent id="finish" />
  </process>
  <signal id="sig" name="Broken signal" />
</definitions>"""})
    for model_id, contents in (
        ("finance/broken", service_task_without_operator), ("finance/enabled", _signal_receiver_contents()),
    ):
        versions.initialize(db_session, "t1", model_id, contents, status="published", display_name=model_id)

    workflow.backfill_signal_starts(db_session, tenant_id="t1")

    for table in (BpmnProcessDefinitionModel, SignalSubscriptionModel):
        assert {row.process_model_identifier for row in db_session.scalars(select(table))} == {"finance/enabled"}
    message, = [record.getMessage() for record in caplog.records if "finance/broken" in record.getMessage()]
    assert "t1" in message and "A Service Task must have an operator" in message


def test_backfill_stops_on_a_database_error(db_session, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from m8flow_backend import workflow
    from m8flow_backend.catalog import versions

    ensure_tenant(db_session, tenant_id="t1", slug="t1", name="t1")
    versions.initialize(
        db_session, "t1", "finance/enabled", _signal_receiver_contents(), status="published", display_name="Enabled",
    )

    def lose_connection(*_args, **_kwargs):
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    monkeypatch.setattr(workflow, "deploy_release", lose_connection)
    with pytest.raises(OperationalError, match="connection lost"):
        workflow.backfill_signal_starts(db_session, tenant_id="t1")


def test_template_import_rejects_unsupported_bpmn_and_stores_nothing(client, db_session, app, tmp_path, monkeypatch):
    from m8flow_backend.models.template import TemplateModel

    _template_storage(app, tmp_path, monkeypatch)
    _editor, token = _login_user(
        client, db_session, username="unsupported-bpmn-editor", groups=["t1:editor"], tenant_id="t1"
    )
    unsupported_bpmn = MINIMAL_BPMN.replace(
        b'<bpmn:startEvent id="StartEvent_1"/>',
        b'<bpmn:startEvent id="StartEvent_1"><bpmn:compensateEventDefinition/></bpmn:startEvent>',
    )
    archive_buffer = BytesIO()
    with ZipFile(archive_buffer, "w") as package:
        package.writestr("diagram.bpmn", unsupported_bpmn)
    headers = _headers(token, **{"X-Template-Key": "unsupported-bpmn", "X-Template-Name": "Unsupported BPMN"})

    imported = client.post(
        "/v1.0/m8flow/templates/import",
        data=archive_buffer.getvalue(),
        content_type="application/zip",
        headers=headers,
    )

    assert imported.status_code == 400, imported.json
    assert imported.json["error_code"] == "unsupported_bpmn"
    message = "Only boundary, intermediate throw and end compensation events are supported"
    assert imported.json["message"] == message
    assert db_session.query(TemplateModel).filter_by(template_key="unsupported-bpmn").count() == 0
    assert not any((tmp_path / "templates").rglob("diagram.bpmn"))

    created = _create_template(client, token, name="Unsupported BPMN", bpmn=unsupported_bpmn)
    assert created.status_code == 400, created.json
    assert created.json["message"] == message
