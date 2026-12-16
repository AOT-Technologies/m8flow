# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Persistent Data Stores through host-on-core execution and PostgreSQL RLS."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
import sqlalchemy as sa

from m8flow_core import api
from m8flow_backend import catalog, workflow
from m8flow_backend.errors import ApiError
from m8flow_backend.models.data_store import DataStoreModel
from m8flow_backend.workflow.data_stores import DatabaseDataStoreProvider

from .support import FIXTURES, new_tenant_id, provision_member, save_model, tenant_session

pytestmark = pytest.mark.usefixtures("host_db")


def test_fresh_migration_excludes_legacy_data_store_tables(admin_engine):
    tables = set(sa.inspect(admin_engine).get_table_names())
    assert "m8flow_data_store" in tables
    assert tables.isdisjoint({"json_data_store", "kkv_data_store", "kkv_data_store_entry"})


def _prepare(tenant):
    with tenant_session(tenant) as session:
        editor = provision_member(session, tenant_id=tenant, role="editor")
        for path in ("stores/first", "stores/second"):
            save_model(session, tenant_id=tenant, user_id=editor.id, path=path, fixture="persistent_data_store.bpmn")
        return editor.id


def test_script_documents_persist_between_models_and_tenants(admin_engine):
    first, second = new_tenant_id("store-a"), new_tenant_id("store-b")
    for tenant in (first, second):
        editor_id = _prepare(tenant)
        for model in ("stores/first", "stores/second"):
            with tenant_session(tenant) as session:
                instance = workflow.start(session, tenant_id=tenant, user_id=editor_id, process_model_identifier=model)
                assert instance.status == "complete"
        with tenant_session(tenant) as session:
            snapshot = DatabaseDataStoreProvider().read(api.DataStoreContext(tenant, "ds", session))
            assert snapshot.value == {"count": 2}
            assert snapshot.version == 2
    with tenant_session(first) as session:
        assert session.scalars(sa.select(DataStoreModel.m8f_tenant_id)).all() == [first]
        # Even a forged provider context cannot read or write another RLS tenant.
        assert DatabaseDataStoreProvider().read(api.DataStoreContext(second, "ds", session)).version == 0
        with pytest.raises(sa.exc.DBAPIError), session.begin_nested():
            DatabaseDataStoreProvider().write(api.DataStoreContext(second, "forbidden", session), {}, 0)
    with admin_engine.connect() as connection:
        assert connection.scalar(sa.select(sa.func.count()).select_from(DataStoreModel).where(
            DataStoreModel.m8f_tenant_id.in_([first, second]),
        )) == 2


@pytest.mark.parametrize("existing", [False, True])
def test_postgres_concurrent_first_insert_and_update(existing):
    tenant = new_tenant_id("store-race")
    _prepare(tenant)
    provider = DatabaseDataStoreProvider()
    if existing:
        with tenant_session(tenant) as session:
            provider.write(api.DataStoreContext(tenant, "ds", session), {"count": 0}, 0)
    barrier = Barrier(2)

    def write(value):
        try:
            with tenant_session(tenant) as session:
                context = api.DataStoreContext(tenant, "ds", session)
                snapshot = provider.read(context)
                barrier.wait(timeout=15)
                provider.write(context, {"winner": value}, snapshot.version)
            return "written"
        except api.DataStoreConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(write, [1, 2])) == ["conflict", "written"]


def test_invalid_store_reference_does_not_replace_saved_file():
    tenant = new_tenant_id("store-invalid")
    editor_id = _prepare(tenant)
    original = (FIXTURES / "persistent_data_store.bpmn").read_text(encoding="utf-8")
    with tenant_session(tenant) as session:
        before = catalog.read_model_file(tenant_id=tenant, process_model_identifier="stores/first", file_name="first.bpmn")
        assert before is not None
        with pytest.raises(ApiError, match="declared store"):
            catalog.save(session, path="stores/first", xml=original.replace('dataStoreRef="ds"', 'dataStoreRef="missing"'),
                         tenant_id=tenant, user_id=editor_id)
        assert catalog.read_model_file(tenant_id=tenant, process_model_identifier="stores/first", file_name="first.bpmn") == before


def test_multiple_store_outputs_rollback_together_on_conflict():
    from m8flow_core.models.process_instance import ProcessInstanceModel

    tenant = new_tenant_id("store-atomic")
    editor_id = _prepare(tenant)
    source = (FIXTURES / "persistent_data_store.bpmn").read_text(encoding="utf-8")
    source = source.replace("</script>", '\nother = {"written": True}</script>').replace(
        "</scriptTask>",
        '<dataOutputAssociation id="second_output"><sourceRef>output2</sourceRef>'
        '<targetRef>ref2</targetRef></dataOutputAssociation></scriptTask>',
    )
    provider = DatabaseDataStoreProvider()

    class FailingSecondOutput:
        def read(self, context):
            return provider.read(context)

        def write(self, context, value, expected_version):
            if context.store_key == "other":
                raise api.DataStoreConflictError("Concurrent second-store update")
            return provider.write(context, value, expected_version)

    with tenant_session(tenant) as session:
        catalog.save(session, path="stores/first", xml=source, tenant_id=tenant, user_id=editor_id)
    with tenant_session(tenant) as session, api.data_store_provider_scope(FailingSecondOutput()):
        with pytest.raises(ApiError) as failure:
            workflow.start(session, tenant_id=tenant, user_id=editor_id, process_model_identifier="stores/first")
        assert failure.value.error_code == "data_store_conflict"
        assert provider.read(api.DataStoreContext(tenant, "ds", session)).version == 0
        assert provider.read(api.DataStoreContext(tenant, "other", session)).version == 0
        assert session.scalar(sa.select(ProcessInstanceModel.status)) == "error"


@pytest.mark.parametrize("connection_api", [False, True])
def test_workflow_and_store_share_caller_rollback(connection_api):
    from m8flow_core.models.process_instance import ProcessInstanceModel
    from m8flow_core.models.bpmn_process_definition import BpmnProcessDefinitionModel

    tenant = new_tenant_id("store-rollback")
    editor_id = _prepare(tenant)
    with tenant_session(tenant) as session:
        definition = session.scalar(sa.select(BpmnProcessDefinitionModel).where(
            BpmnProcessDefinitionModel.m8f_tenant_id == tenant,
        ))
        target = session.connection() if connection_api else session
        instance = api.execute_command(target, api.InitializeProcessInstanceFromDefinitionCommand(
            tenant_id=tenant, bpmn_process_definition_id=definition.id, process_initiator_id=editor_id,
        ))
        instance_id = instance.id
        assert DatabaseDataStoreProvider().read(api.DataStoreContext(tenant, "ds", session)).value == {"count": 1}
        session.rollback()
    with tenant_session(tenant) as session:
        assert DatabaseDataStoreProvider().read(api.DataStoreContext(tenant, "ds", session)).version == 0
        assert session.get(ProcessInstanceModel, instance_id) is None


def test_human_task_continuation_rebinds_store_to_new_session():
    tenant = new_tenant_id("store-resume")
    editor_id = _prepare(tenant)
    source = (FIXTURES / "persistent_data_store.bpmn").read_text(encoding="utf-8")
    source = source.replace(
        '<sequenceFlow id="b" sourceRef="task" targetRef="end"/>',
        '<userTask id="review" name="Review"/>'
        '<scriptTask id="again">'
        '<dataInputAssociation id="read_again"><sourceRef>ref</sourceRef><targetRef>input2</targetRef></dataInputAssociation>'
        '<dataOutputAssociation id="write_again"><sourceRef>output2</sourceRef><targetRef>ref</targetRef></dataOutputAssociation>'
        '<script>ds = {"count": ds["count"] + 1}</script></scriptTask>'
        '<sequenceFlow id="b" sourceRef="task" targetRef="review"/>'
        '<sequenceFlow id="c" sourceRef="review" targetRef="again"/>'
        '<sequenceFlow id="d" sourceRef="again" targetRef="end"/>',
    )
    with tenant_session(tenant) as session:
        catalog.save(session, path="stores/first", xml=source, tenant_id=tenant, user_id=editor_id)
    with tenant_session(tenant) as session:
        instance = workflow.start(session, tenant_id=tenant, user_id=editor_id, process_model_identifier="stores/first")
        assert instance.status == "user_input_required"
        assert DatabaseDataStoreProvider().read(api.DataStoreContext(tenant, "ds", session)).value == {"count": 1}
    with tenant_session(tenant) as session:
        (task,) = workflow.list_pending_tasks(session, tenant_id=tenant, user_id=editor_id)
        workflow.claim(session, tenant_id=tenant, work_item_id=task.id, user_id=editor_id)
        workflow.complete(session, tenant_id=tenant, work_item_id=task.id, user_id=editor_id, task_payload={})
    with tenant_session(tenant) as session:
        assert DatabaseDataStoreProvider().read(api.DataStoreContext(tenant, "ds", session)).value == {"count": 2}
