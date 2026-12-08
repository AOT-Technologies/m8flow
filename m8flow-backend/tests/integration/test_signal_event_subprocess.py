# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Signal handlers on the released core, migrated PostgreSQL schema and RLS."""

import pytest
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.work_item import WorkItemModel

from m8flow_backend import workflow
from m8flow_backend.errors import ApiError

from .signal_event_subprocess_support import exercise_handler_lifecycle, start_handler
from .support import new_tenant_id, provision_member, tenant_session


pytestmark = pytest.mark.usefixtures("host_db")


@pytest.mark.parametrize("interrupting", [None, "true", "false"], ids=["default", "interrupting", "non-interrupting"])
@pytest.mark.parametrize("nested", [False, True], ids=["process", "nested"])
def test_signal_event_subprocess_lifecycle(interrupting, nested):
    exercise_handler_lifecycle(start_handler(interrupting, nested=nested))


@pytest.mark.parametrize("interrupting", ["true", "false"], ids=["interrupting", "non-interrupting"])
def test_signal_handler_work_items_are_tenant_isolated(interrupting):
    runtime = start_handler(interrupting)
    runtime.complete(runtime.task_id("emit1"))
    side_id = runtime.task_id("side")
    other_tenant = new_tenant_id("other-signal-handler")
    with tenant_session(other_tenant) as session:
        other_id = provision_member(session, tenant_id=other_tenant, role="editor").id
    with tenant_session(other_tenant) as session:
        assert session.get(ProcessInstanceModel, runtime.instance_id) is None
        assert session.get(WorkItemModel, side_id) is None
        assert workflow.list_pending_tasks(session, tenant_id=other_tenant, user_id=other_id) == []
    for operation in (workflow.claim, workflow.complete):
        with pytest.raises(ApiError) as raised:
            with tenant_session(other_tenant) as session:
                operation(session, tenant_id=other_tenant, user_id=other_id, work_item_id=side_id)
        assert raised.value.status_code == 404
    assert side_id in runtime.pending()
    runtime.complete(side_id)
