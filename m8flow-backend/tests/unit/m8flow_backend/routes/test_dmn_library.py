# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The tenant DMN library API: drafts, versions, permissions and tenant isolation."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from m8flow_backend import identity
from m8flow_backend.auth import encode_auth_token
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
from m8flow_backend.catalog import dmn_library, versioned
from m8flow_backend.models.dmn_library import DmnLibraryVersion

URL = "/v1.0/m8flow/dmn-library"
TABLE = '<decisionTable id="t"><output id="o" name="result" typeRef="string"/></decisionTable>'


def dmn(name: str = "v1", decisions: str | None = None) -> str:
    decisions = decisions or f'<decision id="discount" name="Discount">{TABLE}</decision>'
    return (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="d" '
        f'name="{name}" namespace="x">{decisions}</definitions>'
    )


@pytest.fixture
def login(client, db_session):
    def _login(role: str, tenant_id: str = "t1", *, grants: bool = True) -> dict[str, str]:
        name = f"{role}-{tenant_id}"
        tenant = identity.ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
        user = identity.ensure_user(
            db_session, username=name, service="https://example.test/realms/m8flow", service_id=name,
        )
        identity.ensure_membership(db_session, user, tenant)
        group = role if role == "super-admin" else f"{tenant_id}:{role}"
        identity.sync_groups(db_session, user=user, group_identifiers=[group], tenant_id=tenant_id)
        if grants:
            identity.import_yaml(db_session, tenant_id=tenant_id)
        db_session.commit()
        client.set_cookie(SELECTED_TENANT_COOKIE_NAME, tenant_id)
        return {"Authorization": f"Bearer {encode_auth_token(user=user)}"}

    return _login


def _create(client, headers, key="discounts", xml=None):
    response = client.post(URL, headers=headers, json={"key": key, "dmn_xml": xml or dmn()})
    assert response.status_code == 201, response.json
    return response.json


def _at(headers, body):
    return {**headers, "If-Match": f'"{body["working_revision"]}"'}


def _publish(client, headers, body):
    response = client.post(f"{URL}/{body['key']}/publish", headers=_at(headers, body))
    assert response.status_code == 200, response.json
    return response.json


def _save(client, headers, body, xml):
    response = client.put(f"{URL}/{body['key']}", headers=_at(headers, body), json={"dmn_xml": xml})
    assert response.status_code == 200, response.json
    return response.json


def test_each_publish_adds_a_version_and_an_old_one_can_be_restored(client, login):
    headers = login("editor")
    draft = _create(client, headers)
    assert (draft["latest_version"], draft["has_unpublished_changes"]) == (None, True)
    assert draft["decisions"] == [{"id": "discount", "name": "Discount"}]

    first = _publish(client, headers, draft)
    assert (first["latest_version"], first["has_unpublished_changes"]) == (1, False)
    assert _publish(client, headers, first)["latest_version"] == 1  # unchanged draft

    first = client.get(f"{URL}/discounts", headers=headers).json
    changed = _save(client, headers, first, dmn("v2"))
    assert changed["has_unpublished_changes"] is True
    assert client.get(URL, headers=headers).json[0]["has_unpublished_changes"] is True
    second = _publish(client, headers, changed)
    assert [row["version"] for row in second["versions"]] == [2, 1]
    assert second["versions"][0]["published_by"] == "editor-t1"
    assert client.get(URL, headers=headers).json[0]["has_unpublished_changes"] is False

    # Version 1 is what was published, whatever happened to the draft since.
    assert client.get(f"{URL}/discounts/versions/1", headers=headers).json["dmn_xml"] == dmn("v1")
    restored = client.post(f"{URL}/discounts/restore", headers=_at(headers, second), json={"version": 1})
    assert restored.status_code == 200
    assert (restored.json["dmn_xml"], restored.json["latest_version"]) == (dmn("v1"), 2)
    assert client.get(f"{URL}/discounts/versions/2", headers=headers).json["dmn_xml"] == dmn("v2")
    assert client.post(
        f"{URL}/discounts/restore", headers=_at(headers, restored.json), json={"version": 9},
    ).status_code == 404


def test_writes_need_the_current_revision(client, login):
    headers = login("editor")
    draft = _create(client, headers)
    saved = _save(client, headers, draft, dmn("v2"))
    for method, path, body in (
        ("put", "", {"dmn_xml": dmn("lost")}), ("post", "/publish", None), ("post", "/restore", {"version": 1}),
    ):
        call = getattr(client, method)
        assert call(f"{URL}/discounts{path}", headers=headers, json=body).status_code == 428, path
        assert call(f"{URL}/discounts{path}", headers=_at(headers, draft), json=body).status_code == 409, path
    unchanged = client.get(f"{URL}/discounts", headers=headers).json
    assert unchanged["dmn_xml"] == dmn("v2")
    assert unchanged["working_revision"] == saved["working_revision"]


def test_a_reused_key_continues_the_version_numbers(client, login, db_session):
    headers = login("editor")
    _publish(client, headers, _create(client, headers))
    assert client.delete(f"{URL}/discounts", headers=headers).status_code == 200
    assert client.get(URL, headers=headers).json == []
    for path in ("", "/versions/1"):
        assert client.get(f"{URL}/discounts{path}", headers=headers).status_code == 404
    assert client.delete(f"{URL}/discounts", headers=headers).status_code == 404

    draft = _create(client, headers, xml=dmn("new"))
    assert (draft["latest_version"], draft["has_unpublished_changes"]) == (None, True)
    assert client.get(URL, headers=headers).json[0]["published_decisions"] == []
    again = _publish(client, headers, draft)
    assert again["latest_version"] == 2
    assert db_session.scalars(
        select(DmnLibraryVersion.dmn_xml).order_by(DmnLibraryVersion.version)
    ).all() == [dmn("v1"), dmn("new")]


@pytest.mark.parametrize(("decisions", "reason"), [
    (f'<decision id="a"><informationRequirement id="i"/>{TABLE}</decision>', "depends on other decisions"),
    ('<decision id="a"><literalExpression id="l"/></decision>', "only decision tables"),
    (f'<decision id="a">{TABLE}</decision><decision id="a">{TABLE}</decision>', "more than once"),
    (f'<decision id="a:b">{TABLE}</decision>', "not allowed"),
    (f'<decision id="a@1">{TABLE}</decision>', "not allowed"),
])
def test_a_decision_that_cannot_run_is_saved_but_not_published(client, login, decisions, reason):
    headers = login("editor")
    draft = _create(client, headers, xml=dmn(decisions=decisions))
    response = client.post(f"{URL}/discounts/publish", headers=_at(headers, draft))
    assert response.status_code == 422
    assert reason in response.json["message"]
    assert client.get(f"{URL}/discounts", headers=headers).json["latest_version"] is None


@pytest.mark.parametrize("xml", [
    "", "not xml", "<definitions/>", '<other><decision id="a"/></other>',
    '<!DOCTYPE d [<!ENTITY e "x">]><definitions><decision id="a">&e;</decision></definitions>',
])
def test_invalid_dmn_is_refused(client, login, xml):
    headers = login("editor")
    response = client.post(URL, headers=headers, json={"key": "bad", "dmn_xml": xml})
    assert (response.status_code, response.json["error_code"]) == (400, "invalid_file_content")
    draft = _create(client, headers)
    assert client.put(
        f"{URL}/discounts", headers=_at(headers, draft), json={"dmn_xml": xml},
    ).status_code == 400


@pytest.mark.parametrize("key", ["", "Upper", "a b", "a:b", "a@1", "-a", "a-", "a\n", "a" * 101])
def test_invalid_keys_are_refused(client, login, key):
    response = client.post(URL, headers=login("editor"), json={"key": key})
    assert (response.status_code, response.json["error_code"]) == (400, "invalid_dmn_key")


def test_a_new_dmn_without_content_can_be_published_and_its_key_is_taken(client, login):
    headers = login("editor")
    created = client.post(URL, headers=headers, json={"key": "late-fees"})
    assert created.status_code == 201
    assert created.json["decisions"][0]["id"] == "Decision_late_fees"
    assert _publish(client, headers, created.json)["latest_version"] == 1
    assert client.post(URL, headers=headers, json={"key": "late-fees"}).status_code == 409


def _writes(client, headers, revision="x"):
    headers = {**headers, "If-Match": revision}
    return [
        client.post(URL, headers=headers, json={"key": "other"}).status_code,
        client.put(f"{URL}/discounts", headers=headers, json={"display_name": "x"}).status_code,
        client.post(f"{URL}/discounts/publish", headers=headers).status_code,
        client.post(f"{URL}/discounts/restore", headers=headers, json={"version": 1}).status_code,
        client.delete(f"{URL}/discounts", headers=headers).status_code,
    ]


def test_view_and_manage_are_separate_permissions(client, login):
    _publish(client, editor := login("editor"), _create(client, editor))
    reads = [URL, f"{URL}/discounts", f"{URL}/discounts/versions/1"]

    viewer = login("viewer")
    assert [client.get(url, headers=viewer).status_code for url in reads] == [200, 200, 200]
    assert _writes(client, viewer) == [403] * 5
    for role in ("reviewer", "submitter", "integrator"):
        headers = login(role)
        assert [client.get(url, headers=headers).status_code for url in reads] == [403, 403, 403], role
        assert _writes(client, headers) == [403] * 5, role

    # The designer asks this endpoint which actions to show.
    for role, expected in (("viewer", False), ("editor", True), ("tenant-admin", True)):
        answer = client.post("/v1.0/permissions-check", headers=login(role), json={
            "requests_to_check": {"/m8flow/dmn-library": ["GET", "POST"], "/m8flow/dmn-library/a": ["PUT", "DELETE"]},
        }).json["results"]
        assert answer["/m8flow/dmn-library"] == {"GET": True, "POST": expected}, role
        assert answer["/m8flow/dmn-library/a"] == {"PUT": expected, "DELETE": expected}, role


def test_the_role_name_alone_gives_no_access(client, login):
    for role in ("editor", "tenant-admin"):
        headers = login(role, grants=False)
        assert client.get(URL, headers=headers).status_code == 403, role
        assert _writes(client, headers) == [403] * 5, role


def test_another_tenants_library_is_out_of_reach(client, login):
    owner = login("editor", "t1")
    _publish(client, owner, _create(client, owner))

    other = login("tenant-admin", "t2")
    assert client.get(URL, headers=other).json == []
    for path in ("/discounts", "/discounts/versions/1"):
        assert client.get(f"{URL}{path}", headers=other).status_code == 404
    assert _writes(client, other)[1:] == [404] * 4
    # The same key in another tenant is a separate DMN.
    assert _create(client, other, xml=dmn("t2"))["latest_version"] is None

    client.set_cookie(SELECTED_TENANT_COOKIE_NAME, "t1")
    assert client.get(f"{URL}/discounts", headers=owner).json["dmn_xml"] == dmn("v1")


def test_super_admin_lists_every_tenant_and_writes_to_the_selected_one(client, login):
    for tenant_id in ("t1", "t2"):
        _create(client, login("editor", tenant_id))
    root = login("super-admin")
    client.delete_cookie(SELECTED_TENANT_COOKIE_NAME)
    assert [row["tenant_id"] for row in client.get(URL, headers=root).json] == ["t1", "t2"]
    assert client.delete(f"{URL}/discounts", headers=root).status_code == 400
    assert client.delete(f"{URL}/discounts?tenantId=t2", headers=root).status_code == 200
    assert [row["tenant_id"] for row in client.get(URL, headers=root).json] == ["t1"]


def test_writes_do_not_read_every_process_model(client, login, monkeypatch):
    headers = login("editor")

    def scanned(*_args):
        raise AssertionError("a write looked up the DMN's process models")

    monkeypatch.setattr(dmn_library, "usage", scanned)
    published = _publish(client, headers, _save(client, headers, _create(client, headers), dmn("v2")))
    restored = client.post(f"{URL}/discounts/restore", headers=_at(headers, published), json={"version": 1})
    assert restored.status_code == 200
    assert "used_by" not in restored.json


def test_a_dmn_in_use_shows_its_models_and_cannot_be_deleted(client, login, db_session):
    headers = login("editor")
    _publish(client, headers, _create(client, headers))
    bpmn = (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:s="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="x"><process id="p" isExecutable="true">'
        '<businessRuleTask id="b"><extensionElements><s:calledDecisionId>library:discounts:discount@1'
        "</s:calledDecisionId></extensionElements></businessRuleTask></process></definitions>"
    )
    versioned.create(db_session, "t1", "orders/uses", name="Uses it", files={"main.bpmn": bpmn.encode()})
    db_session.commit()

    assert client.get(f"{URL}/discounts", headers=headers).json["used_by"] == [
        {"process_model_id": "orders/uses", "display_name": "Uses it", "draft_versions": ["1"], "published_versions": []}
    ]
    refused = client.delete(f"{URL}/discounts", headers=headers)
    assert (refused.status_code, refused.json["error_code"]) == (409, "dmn_in_use")
    assert "Uses it" in refused.json["message"]
    assert client.get(f"{URL}/discounts", headers=headers).status_code == 200
    assert client.get(URL, headers=headers).json[0]["published_decisions"] == [{"id": "discount", "name": "Discount"}]

    # The same key in another tenant is not in use there.
    other = login("editor", "t2")
    _create(client, other)
    assert client.get(f"{URL}/discounts", headers=other).json["used_by"] == []
    assert client.delete(f"{URL}/discounts", headers=other).status_code == 200
