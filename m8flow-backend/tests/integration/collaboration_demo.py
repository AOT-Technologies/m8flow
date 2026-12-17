# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Shared published-demo route scenario for SQLite and PostgreSQL RLS."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_backend.app import create_app
from m8flow_backend.auth import encode_auth_token
from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME
from m8flow_backend.catalog import versioned

from .support import new_tenant_id, provision_member, tenant_session

DEMO = Path(__file__).resolve().parents[1] / "fixtures/collaboration-demo"
MODEL = "orders/collaboration-demo"
MODEL_ROUTE = "/v1.0/m8flow/process-models/orders:collaboration-demo"


def assert_published_demo_starts(start_route):
    tenant = new_tenant_id("demo-order")
    other_tenant = new_tenant_id("demo-other")
    with tenant_session(tenant) as session:
        user = provision_member(session, tenant_id=tenant, role="editor")
        versioned.create(
            session, tenant, MODEL, name="Sample Collaboration",
            files={path.name: path.read_bytes() for path in DEMO.iterdir()},
            primary="demo-bpmn-08-collaboration.bpmn",
        )
        headers = {"Authorization": f"Bearer {encode_auth_token(user=user)}"}
    with tenant_session(other_tenant) as session:
        other = provision_member(session, tenant_id=other_tenant, role="editor")
        other_headers = {"Authorization": f"Bearer {encode_auth_token(user=other)}"}

    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        draft = client.get(MODEL_ROUTE, headers=headers)
        assert draft.status_code == 200, draft.text
        published = client.post(f"{MODEL_ROUTE}/publish", headers={
            **headers, "If-Match": f'"{draft.json()["working_revision"]}"',
        })
        assert published.status_code == 200, published.text
        detail = client.get(MODEL_ROUTE, headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["collaboration_participants"] == [
            {"id": "Order", "name": "Order", "startable": True},
            {"id": "Fulfilment", "name": "Fulfilment", "startable": False},
        ]

        def start(**options):
            if start_route == "thin":
                return client.post("/v1.0/process-instances", headers=headers, json={
                    "process_model_identifier": MODEL, **options,
                })
            return client.post(f"{MODEL_ROUTE}/start", headers=headers, json=options)

        instance_ids = set()
        for key in ("demo-order-123", None):
            options = {"bpmn_process_id": "Order"}
            if key is not None:
                options["collaboration_correlation_key"] = key
            response = start(**options)
            assert response.status_code == 201, response.text
            body = response.json()
            assert body["status"] == "user_input_required"
            if key is None:
                assert body["collaboration_correlation_key"]
                assert body["collaboration_correlation_key"] != "demo-order-123"
            else:
                assert body["collaboration_correlation_key"] == key
            instance_ids.add(body["id"])
            tasks = client.get("/v1.0/tasks", headers=headers)
            assert tasks.status_code == 200, tasks.text
            assert [(t["task_name"], t["task_title"]) for t in tasks.json()
                    if t["process_instance_id"] == body["id"]] == [("approve_order", "Approve order")]
        assert len(instance_ids) == 2
        for instance_id in instance_ids:
            instance = client.get(f"/v1.0/m8flow/process-instances/{instance_id}", headers=headers)
            assert instance.status_code == 200, instance.text
            assert instance.json()["id"] == instance_id
            assert instance.json()["status"] == "user_input_required"
        rejected = start(bpmn_process_id="Fulfilment")
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error_code"] == "collaboration_participant_not_startable"

        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, other_tenant)
        hidden = client.get(MODEL_ROUTE, headers=other_headers)
        assert hidden.status_code == 404, hidden.text
        for instance_id in instance_ids:
            hidden = client.get(f"/v1.0/m8flow/process-instances/{instance_id}", headers=other_headers)
            assert hidden.status_code == 404, hidden.text
        for route in ("tasks", "process-instances"):
            response = client.get(f"/v1.0/{route}", headers=other_headers)
            assert response.status_code == 200, response.text
            assert response.json() == []

    with tenant_session(tenant) as session:
        stored = list(session.scalars(select(ProcessInstanceModel).where(
            ProcessInstanceModel.m8f_tenant_id == tenant,
        )))
        assert {instance.id for instance in stored} == instance_ids
        assert all(instance.status == "user_input_required" for instance in stored)
