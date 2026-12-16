# Search M8Flow tasks from Formsflow

Send `POST /v2.0/m8flow/task-review/search` through the Formsflow gateway. Forward
the reviewer's credentials and the `m8flow_selected_tenant` cookie. Use the M8Flow
tenant row ID in `tenantId` when making a super-admin query. For a regular reviewer,
the server derives the tenant and task visibility from the selected tenant and
candidate assignments.

```json
{
  "filters": {
    "state": "open",
    "process_model_identifiers": ["finance/approval"],
    "assignee": "me"
  },
  "variables": [
    {"scope": "process", "name": "amount", "type": "number", "operator": "gt", "value": 5000},
    {"scope": "task", "name": "department", "type": "string", "operator": "like", "value": "Fin%"}
  ],
  "columns": [{"scope": "process", "name": "amount"}],
  "sort": {"by": "created_at", "dir": "desc"},
  "page": 1,
  "per_page": 20,
  "include_filter_options": true
}
```

The response has `results` and `pagination.total`. Variable values are keyed by
scope and name, for example `variables.process.amount`. An absent value has no
key. With `include_filter_options`, the response also includes the authorized
process, task, lane group, and variable choices. Task choices use BPMN IDs and
include their process model identifiers. For form filters, Formsflow resolves
its form to the linked process and task IDs.

Save the search criteria and column settings in Formsflow. Replay them as the
current reviewer, setting `page` for the current request. Multiple filters are
combined with AND. Choices inside an identifier list or a variable `in` predicate
are combined with OR. `assignee` accepts a user ID, `me`, or `unassigned`. Date
ranges use an inclusive `*_from` and an exclusive `*_to`, both with offsets.
Use the V2 OpenAPI specification for the full schema.

| Type | Operators |
| --- | --- |
| `string` | `eq`, `neq`, `in`, `like`, `not_like` |
| `number`, `date` | `eq`, `neq`, `in`, `gt`, `gteq`, `lt`, `lteq` |
| `boolean` | `eq`, `neq`, `in` |

`like` and `not_like` are case-insensitive. Use SQL wildcards (`%`, `_`) and
escape them with a backslash to search for them literally. Missing values match
none of the operators. Variable dates accept an ISO date or a timestamp with an
offset. Dates are normalized to UTC. An ISO date starts at midnight UTC.
To sort by a variable, use `{"by":"variable","scope":"process","name":"amount","type":"number","dir":"desc"}`.
Completed work uses values captured at completion. Historical rows predating the
index can have missing values.

## Enable variable search for a tenant

1. Install a released core package that includes task variable search and apply
   the host Alembic migrations. Keep the feature off during the backfill.
2. Prepare BPMN XML containing the model's full approved allowlist. Place a
   `<m8flow:searchVariable name="amount" type="number"/>` in the process's BPMN
   `extensionElements`, using the namespace
   `https://m8flow.io/schema/bpmn/1.0`. To expose task-local data, place the
   declaration on the relevant user task and use `source` for a different task
   mapping key. The process and task IDs must match imported definitions.
3. Configure and backfill the tenant and model from the backend environment.

   ```sh
   python bin/backfill_task_search_variables.py --tenant-id acme \
     --process-model finance/approval --declarations approval.bpmn
   ```

   After an interruption, use the last committed `--after-id` and
   `--through-id` reported by the command. Omit `--declarations` when resuming.
   Rerun after changing the allowlist. Removed variables stop being returned
   as soon as that configuration is committed.
4. Add the tenant ID to the comma-separated `M8FLOW_TASK_VARIABLE_SEARCH_TENANTS`
   setting on the backend. Verify variable search and saved-criteria replay
   through the gateway with a signed-in reviewer. Remove the tenant ID from
   that setting to pause variable search. Standard filters remain available,
   and requests for variable criteria, columns, or sorting return `503`.

Review search latency with totals and columns on the pilot tenant. Monitor
workflow write latency and backfill failures without logging variable values.
