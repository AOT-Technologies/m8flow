# Receive Task message delivery

Receive Tasks use the existing `POST /v1.0/m8flow/messages/correlate` endpoint.
The task references a named BPMN message through `messageRef`. Its optional
`spiffworkflow:messageVariable` receives the complete JSON payload.

The regression fixtures preserve the supplied examples:

- `tests/fixtures/receive_tasks/row47b-receive-task-simple.bpmn` has no correlation
  declarations. Start one instance, then send `row47b Payment received` with a
  unique `deliveryId` and `payload: {"payment": {"amount": 300}}`.
- `tests/fixtures/receive_tasks/row47-receive-task-correlation.bpmn` binds
  `order_id` to `payment/orderId`. Start two instances and complete their order
  forms with integer values 501 and 502. Send `row47 Payment received` with
  `payload: {"payment": {"orderId": 502, "amount": 300}}`. Only order 502 should
  complete, with `order_status` set to `Paid` and `paid_amount` set to 300.

Delivery selects exactly one waiting task in the active tenant. No match returns
404; multiple matches return 409. If the request names a `processInstanceId` and
that instance is suspended, in error, ended, or not waiting for the message, it
returns 409. For an uncorrelated message, use the existing
`processInstanceId` or `processDefinitionId` selectors to narrow the lookup.
Identical retries reuse the committed receipt. A changed request using the same
delivery ID returns 409. Messages arriving before the task waits are not buffered.

Route permission and core command authorization remain required. The default
message-delivery grant belongs to tenant administrators; another integration
user needs an explicit `execute` grant for `/m8flow/messages/correlate` with
command `message.correlate`. This change does not alter role grants.

## Core release and deployment

The backend pins `m8flow-core==1.1.0b9` from PyPI. This release registers durable
Receive Task subscriptions and supports recovering waits in archived called
processes. The host rejects Receive Task models when core lacks this support.

From `m8flow-backend`, run `uv run --locked alembic -c migrations/alembic.ini upgrade head`
before starting the upgraded backend or scheduler. The host migration chain
through `core_signal_start_progress` installs the signal-start progress and
conditional-start tables required by beta 9 and applies PostgreSQL tenant
policies. Follow the [upgrade and rollback guide](../../docs/how-to/upgrade.md)
for backups and rollback instructions.

From `m8flow-backend`, verify the locked dependencies and run the checks before
deployment.

```text
uv lock --check
uv run --locked pytest tests/unit/m8flow_backend/test_catalog_receive_tasks.py tests/unit/m8flow_backend/test_catalog_collaboration.py tests/unit/m8flow_backend/test_catalog_unsupported_constructs.py tests/unit/m8flow_backend/routes/test_templates_controller.py tests/unit/m8flow_backend/test_core_contract.py
uv run --locked pytest tests/integration/test_receive_tasks.py tests/integration/test_message_correlation.py tests/integration/test_collaboration.py tests/integration/test_schema_matches_core.py
uv run --locked ruff check src tests
```

The integration suite requires `M8FLOW_TEST_POSTGRES_URI` and creates disposable
databases and a runtime role without superuser or RLS bypass privileges. It tests
both samples with a permitted non-admin editor, a denied submitter and a second
tenant. It also exercises mixed correlated and uncorrelated waits in one
process and recovery of missing subscriptions under tenant RLS. Template tests
build ZIPs in memory from the original BPMN and forms.

## Recover existing stuck instances

After deploying the fixed core, stop workflow writers and run the maintenance
function in a host-managed transaction for each affected tenant. Use the host
tenant context and session so PostgreSQL RLS remains active. The host resolves
called-process BPMN from the release recorded when the parent instance started.

```python
from m8flow_backend.auth.tenant_context import reset_context_tenant_id, set_context_tenant_id
from m8flow_backend.db import get_session_factory
from m8flow_backend.workflow import recover_message_subscriptions

context = set_context_tenant_id(tenant_id)
try:
    with get_session_factory()() as session, session.begin():
        upgraded = recover_message_subscriptions(session, tenant_id=tenant_id)
finally:
    reset_context_tenant_id(context)
```

Run this from an initialized host environment with its RLS hook installed.
For unversioned instances, pass `legacy_resolver=` to supply the original child
BPMN for the instance ID and called element. The maintenance logs waits whose
original source cannot be resolved. Supply their archived BPMN and rerun the
operation.
The operation preserves task IDs, workflow data and completed tasks; it does not
execute workflow steps. Repeating it is safe. Suspended snapshots are upgraded
but remain ineligible until resumed. Terminal instances are untouched.

Instantiating Receive Tasks, Receive Tasks after event-based gateways and
external receive delivery in deployments with multiple executable pools remain
unsupported. Existing message-event and collaboration delivery is unchanged.
