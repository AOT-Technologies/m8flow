# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Run external message correlation over HTTP against the real Postgres runtime role."""

from __future__ import annotations

import pytest

from .support import new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")

# Synthetic examples of the historical namespace format, unrelated to a ticket.
_HISTORICAL_NAMESPACE = "m8f_1"
_LEGACY_CORE_MARKER = f"{_HISTORICAL_NAMESPACE}_message_correlation"
_LEGACY_SCHEMA_REVISION = f"{_HISTORICAL_NAMESPACE}_core_message_schema"
_LEGACY_OWNERSHIP = f"m8flow_{_HISTORICAL_NAMESPACE}_message_ownership"
_LEGACY_CHECK_PREFIX = f"ck_{_HISTORICAL_NAMESPACE}_"


ROUTE = "/v1.0/m8flow/messages/correlate"


@pytest.mark.parametrize("legacy_revision", [
    _LEGACY_SCHEMA_REVISION, f"{_HISTORICAL_NAMESPACE}_merge_host_heads",
    f"{_HISTORICAL_NAMESPACE}_merge_nats_permissions", f"{_HISTORICAL_NAMESPACE}_merge_run_stats",
    "f4254352d453", "c1e4f5a6b7d8",
])
def test_legacy_host_stamps_preserve_live_message_waits(admin_engine, monkeypatch, legacy_revision):
    from pathlib import Path

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from m8flow_core.models import MessageDeliveryReceiptModel, MessageSubscriptionModel, ProcessInstanceModel

    from m8flow_backend import workflow

    tenant = new_tenant_id("legacy-message")
    with tenant_session(tenant) as session:
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        admin_id = admin.id
        save_model(session, tenant_id=tenant, user_id=admin_id, path="payment", fixture="message_waiting.bpmn")
        instances = [
            workflow.start(
                session, tenant_id=tenant, user_id=admin_id, process_model_identifier="payment",
                submission_metadata={"case_number": case_number, "region": "west"},
            ).id
            for case_number in (18, 19)
        ]
    delivery = dict(
        tenant_id=tenant, user_id=admin_id, message_name="Payment received", delivery_id="legacy-payment",
        payload={"payment": {"caseNumber": 18, "region": "west"}},
    )
    with tenant_session(tenant) as session:
        assert workflow.correlate_message(session, **delivery).process_instance_id == instances[0]
        subscription_table = MessageSubscriptionModel.__table__
        subscriptions = session.execute(sa.select(subscription_table).where(
            subscription_table.c.m8f_tenant_id == tenant,
        )).mappings().all()
        assert len(subscriptions) == 1

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    revision = ScriptDirectory.from_config(cfg).get_revision("core_message_schema").module
    ownership = revision.OWNERSHIP
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", admin_engine.url.render_as_string(hide_password=False))
    with admin_engine.begin() as connection:
        markers = dict(connection.execute(sa.select(ownership)).tuples().all())
        for name, marker in markers.items():
            if name in revision.TABLES and marker.startswith("ck_message_schema_"):
                legacy_marker = marker.replace("ck_message_schema_", _LEGACY_CHECK_PREFIX, 1)
                connection.execute(sa.DDL(f'ALTER TABLE "{name}" RENAME CONSTRAINT "{marker}" TO "{legacy_marker}"'))
                connection.execute(ownership.update().where(ownership.c.table_name == name).values(
                    creation_marker=legacy_marker,
                ))
        markers = dict(connection.execute(sa.select(ownership)).tuples().all())
        connection.execute(ownership.update().where(ownership.c.table_name == ownership.name).values(
            table_name=_LEGACY_OWNERSHIP, creation_marker=_LEGACY_SCHEMA_REVISION,
        ))
        connection.exec_driver_sql(
            f"ALTER TABLE m8flow_message_schema_ownership RENAME TO {_LEGACY_OWNERSHIP}"
        )
        connection.execute(sa.text("UPDATE alembic_version_m8flow SET version_num = :legacy"), {"legacy": legacy_revision})
    try:
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        with admin_engine.connect() as connection:
            assert dict(connection.execute(sa.select(ownership)).tuples().all()) == markers
            assert connection.scalar(sa.select(revision.VERSION.c.version_num)) == revision.CORE_HEAD
        with tenant_session(tenant) as session:
            assert session.execute(sa.select(subscription_table).where(
                subscription_table.c.m8f_tenant_id == tenant,
            )).mappings().all() == subscriptions
            assert session.get(MessageDeliveryReceiptModel, (tenant, "legacy-payment")) is not None
            assert workflow.correlate_message(session, **delivery).process_instance_id == instances[0]
            assert session.get(ProcessInstanceModel, instances[1]).status == "waiting"
            remaining = workflow.correlate_message(session, **{
                **delivery, "delivery_id": "remaining-payment",
                "payload": {"payment": {"caseNumber": 19, "region": "west"}},
            })
            assert remaining.process_instance_id == instances[1]
            assert session.get(ProcessInstanceModel, instances[1]).status == "complete"
    finally:
        command.upgrade(cfg, "head")


@pytest.mark.parametrize(
    ("previous_revision", "preinstalled"),
    [("c81d2e3f4a56", False), ("core_message_schema", False), ("c81d2e3f4a56", True)],
)
def test_postgres_upgrade_from_both_previous_heads(admin_engine, monkeypatch, tmp_path, previous_revision, preinstalled):
    from datetime import UTC, datetime
    from pathlib import Path
    from uuid import uuid4

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from m8flow_core.models import Base

    schema = f"messages_upgrade_{uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(admin_engine.url.update_query_dict({"options": f"-c search_path={schema}"}))
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    try:
        command.upgrade(cfg, previous_revision)
        if preinstalled:
            revision = ScriptDirectory.from_config(cfg).get_revision("core_message_schema").module
            with engine.begin() as connection:
                for table, name in revision.PARENT_INDEXES.items():
                    if name not in {index["name"] for index in sa.inspect(connection).get_indexes(table)}:
                        connection.execute(sa.text(f"CREATE UNIQUE INDEX {name} ON {table} (m8f_tenant_id, id)"))
                for name in revision.TABLES:
                    Base.metadata.tables[name].create(connection, checkfirst=True)
                connection.execute(revision.VERSION.update().values(version_num=revision.CORE_HEAD))
                connection.execute(Base.metadata.tables["message_delivery_receipt"].insert().values(
                    m8f_tenant_id="m8flow", delivery_id="core-owned-receipt", request_digest="a" * 64,
                    delivered_at=datetime.now(UTC),
                ))
        with engine.begin() as connection:
            connection.execute(sa.text("UPDATE m8flow_tenant SET slug = 'retained-tenant' WHERE id = 'm8flow'"))
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        with engine.connect() as connection:
            assert connection.execute(sa.text(
                "SELECT version_num FROM m8flow_core_alembic_version"
            )).scalars().all() == ["k2l3m4n5o6p7"]
            assert connection.scalar(sa.text("SELECT version_num FROM alembic_version_m8flow")) == (
                ScriptDirectory.from_config(cfg).get_current_head()
            )
            assert connection.scalar(sa.text("SELECT slug FROM m8flow_tenant WHERE id = 'm8flow'")) == "retained-tenant"
            assert {"message_subscription", "message_delivery_receipt", "m8flow_process_model_release"} <= set(
                sa.inspect(connection).get_table_names()
            )
        command.downgrade(cfg, previous_revision)
        if preinstalled:
            with engine.connect() as connection:
                assert set(revision.TABLES) <= set(sa.inspect(connection).get_table_names())
                assert connection.scalar(sa.text("SELECT delivery_id FROM message_delivery_receipt")) == (
                    "core-owned-receipt"
                )
        command.upgrade(cfg, "head")
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT slug FROM m8flow_tenant WHERE id = 'm8flow'")) == "retained-tenant"
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.schema.DropSchema(schema, cascade=True))


def test_external_message_http_delivery_is_scoped_to_the_authorized_tenant():
    from m8flow_core.models import MessageDeliveryReceiptModel, ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant = new_tenant_id("message")
    other_tenant = new_tenant_id("other")
    model = "payments/wait"

    def prepare(tenant_id):
        with tenant_session(tenant_id) as session:
            admin = provision_member(session, tenant_id=tenant_id, role="tenant-admin")
            ordinary = provision_member(session, tenant_id=tenant_id, role="submitter")
            save_model(session, tenant_id=tenant_id, user_id=admin.id, path=model, fixture="message_waiting.bpmn")
            return admin.id, encode_auth_token(user=admin), encode_auth_token(user=ordinary)

    def start(tenant_id, user_id, cases):
        with tenant_session(tenant_id) as session:
            return [
                workflow.start(
                    session, tenant_id=tenant_id, user_id=user_id, process_model_identifier=model,
                    submission_metadata={"case_number": number, "region": "west"},
                ).id
                for number in cases
            ]

    admin_id, admin_token, ordinary_token = prepare(tenant)
    other_admin_id, other_admin_token, _ = prepare(other_tenant)
    one, two, duplicate_one, duplicate_two = start(tenant, admin_id, [18, 19, 20, 20])
    [other] = start(other_tenant, other_admin_id, [18])

    body = {
        "messageName": "Payment received",
        "deliveryId": "payment-18",
        "payload": {"payment": {"caseNumber": 18, "region": "west"}},
    }

    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        assert client.post(ROUTE, headers=bearer(ordinary_token), json=body).status_code == 403
        assert client.post(ROUTE, headers=bearer(admin_token), json={**body, "payload": []}).status_code == 400
        ambiguous = client.post(ROUTE, headers=bearer(admin_token), json={
            **body, "deliveryId": "ambiguous", "payload": {"payment": {"caseNumber": 20, "region": "west"}},
        })
        assert ambiguous.status_code == 409, ambiguous.text
        assert ambiguous.json()["error_code"] == "ambiguous_message_correlation"
        absent = client.post(ROUTE, headers=bearer(admin_token), json={
            **body, "deliveryId": "absent", "payload": {"payment": {"caseNumber": 999, "region": "west"}},
        })
        assert absent.status_code == 404, absent.text
        delivered = client.post(ROUTE, headers=bearer(admin_token), json=body)
        assert delivered.status_code == 200, delivered.text
        receipt = delivered.json()
        assert receipt["processInstanceId"] == one
        assert receipt["outcome"] == "delivered"
        assert client.post(ROUTE, headers=bearer(admin_token), json=body).json() == receipt
        conflict = client.post(ROUTE, headers=bearer(admin_token), json={**body, "processInstanceId": two})
        assert conflict.status_code == 409
        assert conflict.json()["error_code"] == "message_delivery_conflict"
        missed = client.post(ROUTE, headers=bearer(admin_token), json={
            **body, "deliveryId": "wrong-tenant", "processInstanceId": other,
        })
        assert missed.status_code == 404
        second_delivery = client.post(ROUTE, headers=bearer(admin_token), json={
            **body, "deliveryId": "payment-19", "payload": {"payment": {"caseNumber": 19, "region": "west"}},
        })
        assert second_delivery.status_code == 200, second_delivery.text
        assert second_delivery.json()["processInstanceId"] == two
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, other_tenant)
        other_delivery = client.post(ROUTE, headers=bearer(other_admin_token), json=body)
        assert other_delivery.status_code == 200, other_delivery.text
        assert other_delivery.json()["processInstanceId"] == other

    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, one).status == "complete"
        assert session.get(ProcessInstanceModel, two).status == "complete"
        assert session.get(ProcessInstanceModel, duplicate_one).status == "waiting"
        assert session.get(ProcessInstanceModel, duplicate_two).status == "waiting"
        assert session.get(ProcessInstanceModel, other) is None
        assert session.get(MessageDeliveryReceiptModel, (other_tenant, "payment-18")) is None


def test_both_message_selectors_must_identify_the_same_wait():
    from pathlib import Path

    from m8flow_core.models import MessageDeliveryReceiptModel, MessageSubscriptionModel, ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    tenant = new_tenant_id("selectors")
    with tenant_session(tenant) as session:
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        token = encode_auth_token(user=admin)
        instance_ids = []
        source = (Path(__file__).resolve().parents[1] / "fixtures" / "message_waiting.bpmn").read_text(encoding="utf-8")
        for index, model in enumerate(("selectors/first", "selectors/second")):
            # Distinct BPMN processes produce distinct definitions; changing
            # only the catalog path may reuse the same content-addressed one.
            xml = source.replace("wait_for_payment", f"wait_for_payment_{index}")
            save_model(session, tenant_id=tenant, user_id=admin.id, path=model, fixture="message_waiting.bpmn", xml=xml)
            instance_ids.append(workflow.start(
                session, tenant_id=tenant, user_id=admin.id, process_model_identifier=model,
                submission_metadata={"case_number": 18, "region": "west"},
            ).id)
        first, second = instance_ids
        subscriptions = session.query(MessageSubscriptionModel).filter_by(m8f_tenant_id=tenant).all()
        definitions = {item.process_instance_id: item.process_definition_id for item in subscriptions}
        assert definitions[first] != definitions[second]

    body = {
        "messageName": "Payment received", "deliveryId": "selector-retry",
        "payload": {"payment": {"caseNumber": 18, "region": "west"}},
        "processDefinitionId": definitions[first], "processInstanceId": second,
    }
    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        headers = {"Authorization": f"Bearer {token}"}
        mismatch = client.post(ROUTE, headers=headers, json=body)
        assert mismatch.status_code == 404, mismatch.text
        assert mismatch.json()["error_code"] == "not_found"
        with tenant_session(tenant) as session:
            assert session.get(MessageDeliveryReceiptModel, (tenant, body["deliveryId"])) is None
            assert [session.get(ProcessInstanceModel, instance).status for instance in instance_ids] == [
                "waiting", "waiting",
            ]
            assert session.query(MessageSubscriptionModel).filter_by(m8f_tenant_id=tenant).count() == 2

        matching = {**body, "processInstanceId": first}
        delivered = client.post(ROUTE, headers=headers, json=matching)
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["processInstanceId"] == first
        assert client.post(ROUTE, headers=headers, json=matching).json() == delivered.json()

    with tenant_session(tenant) as session:
        assert session.get(ProcessInstanceModel, first).status == "complete"
        assert session.get(ProcessInstanceModel, second).status == "waiting"
        assert session.query(MessageSubscriptionModel).filter_by(
            m8f_tenant_id=tenant, process_instance_id=second,
        ).count() == 1


def test_external_message_requires_a_concrete_tenant_without_dispatch(monkeypatch):
    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.identity import ensure_user, sync_groups

    with tenant_session(None) as session:
        user = ensure_user(
            session, username=new_tenant_id("platform-admin"), service="local", service_id=new_tenant_id("admin"),
        )
        sync_groups(session, user=user, group_identifiers=["super-admin"], tenant_id="m8flow")
        token = encode_auth_token(user=user)

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("A message must never dispatch without a concrete active tenant")

    monkeypatch.setattr(workflow, "correlate_message", unexpected_dispatch)
    with create_app().test_client() as client:
        response = client.post(ROUTE, headers={"Authorization": f"Bearer {token}"}, json={
            "messageName": "Payment received", "deliveryId": "no-tenant", "payload": {},
        })
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "tenant_required"


_CORRELATED_CATCH = """<intermediateCatchEvent id="payment_catch">
      <messageEventDefinition messageRef="tns:payment_message"/>
    </intermediateCatchEvent>"""
_PAYMENT = '<messageEventDefinition messageRef="tns:payment_message"/>'
_MAIN = (
    '<startEvent id="start"/><userTask id="work"/><endEvent id="end"/>'
    '<sequenceFlow id="to_payment" sourceRef="start" targetRef="work"/>'
    '<sequenceFlow id="from_payment" sourceRef="work" targetRef="end"/>'
)
_CATCHES = {
    "boundary": (
        '<boundaryEvent id="payment_catch" attachedToRef="work" cancelActivity="{interrupting}">'
        f"{_PAYMENT}</boundaryEvent>"
        '<endEvent id="paid"/><sequenceFlow id="to_paid" sourceRef="payment_catch" targetRef="paid"/>'
    ),
    "event-subprocess": (
        '<subProcess id="handler" triggeredByEvent="true">'
        f'<startEvent id="payment_catch" isInterrupting="{{interrupting}}">{_PAYMENT}</startEvent>'
        '<endEvent id="paid"/><sequenceFlow id="to_paid" sourceRef="payment_catch" targetRef="paid"/>'
        "</subProcess>"
    ),
}


def _core_delivers() -> bool:
    from m8flow_backend.catalog import _core_delivers_boundary_and_event_subprocess_messages

    return _core_delivers_boundary_and_event_subprocess_messages()


@pytest.mark.skipif(not _core_delivers(), reason="installed m8flow-core delivers only inline message catches")
@pytest.mark.parametrize("interrupting", [True, False], ids=["interrupting", "non-interrupting"])
@pytest.mark.parametrize("catch", _CATCHES)
def test_boundary_and_event_subprocess_messages_deliver_over_http(catch, interrupting):
    from m8flow_core.models import ProcessInstanceModel

    from m8flow_backend import workflow
    from m8flow_backend.app import create_app
    from m8flow_backend.auth import encode_auth_token
    from m8flow_backend.auth.tenant_context import SELECTED_TENANT_COOKIE_NAME

    from .support import FIXTURES

    source = (FIXTURES / "message_waiting.bpmn").read_text(encoding="utf-8")
    start, end = source.index('    <startEvent id="start"/>'), source.index("    <correlationSubscription")
    xml = source[:start] + _MAIN + _CATCHES[catch].format(interrupting=str(interrupting).lower()) + source[end:]
    assert _CORRELATED_CATCH in source

    tenant = new_tenant_id("message-catch")
    model = "payments/catch"
    with tenant_session(tenant) as session:
        admin = provision_member(session, tenant_id=tenant, role="tenant-admin")
        admin_id, token = admin.id, encode_auth_token(user=admin)
        save_model(session, tenant_id=tenant, user_id=admin_id, path=model, fixture="", xml=xml)
        instance_id = workflow.start(
            session, tenant_id=tenant, user_id=admin_id, process_model_identifier=model,
            submission_metadata={"case_number": 18, "region": "west"},
        ).id
        workflow.suspend_instance(session, tenant_id=tenant, process_instance_id=instance_id, user_id=admin_id)

    def deliver(client, delivery_id):
        return client.post(ROUTE, headers={"Authorization": f"Bearer {token}"}, json={
            "messageName": "Payment received", "deliveryId": delivery_id,
            "payload": {"payment": {"caseNumber": 18, "region": "west"}},
        })

    with create_app().test_client() as client:
        client.cookies.set(SELECTED_TENANT_COOKIE_NAME, tenant)
        assert deliver(client, "while-suspended").status_code == 404
        with tenant_session(tenant) as session:
            workflow.resume_instance(session, tenant_id=tenant, process_instance_id=instance_id, user_id=admin_id)
        delivered = deliver(client, "after-resume")
        assert delivered.status_code == 200, delivered.text
        assert delivered.json()["processInstanceId"] == instance_id
        assert delivered.json()["outcome"] == "delivered"
        again = deliver(client, "second")
        assert again.status_code == (404 if interrupting else 200), again.text

    with tenant_session(tenant) as session:
        status = session.get(ProcessInstanceModel, instance_id).status
        assert status == ("complete" if interrupting else "user_input_required")
