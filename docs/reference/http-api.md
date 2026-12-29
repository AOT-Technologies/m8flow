# HTTP API

The backend serves versioned APIs on port 6840. This page covers the prefixes,
authentication, tenant selection, errors, and the endpoints you use most.

## Prefixes and the OpenAPI spec

| Prefix | Defined in | Contents |
|---|---|---|
| `/v1.0/m8flow/` | `m8flow-backend/src/m8flow_backend/api-v1.yml` (OpenAPI 3) | V1 contract for catalog, process instances, Task Review, templates, tenants, invitations, connectors, API keys, NATS, and MCP tools |
| `/v2.0/m8flow/` | `m8flow-backend/src/m8flow_backend/api-v2.yml` (OpenAPI 3) | V2 contract for the same API areas, independently versioned from V1 |
| `/v{version}/` | `m8flow-backend/src/m8flow_backend/routes/v1.py` | Sign-in, health, permission checks, tasks, instance starts, and secrets |

Currently, `{version}` is `1.0` or `2.0`. V1 remains the default for existing
clients. V2 currently uses the same handlers and request/response contract as
V1; endpoint-specific behavior or schemas will diverge only when that
endpoint's contract changes. See the [versioning policy](versioning.md) for
the compatibility guarantee.

Connexion validates requests against the OpenAPI spec for the requested version. The interactive API reference
is at `http://localhost:6840/v1.0/m8flow/ui` for V1 or
`http://localhost:6840/v2.0/m8flow/ui` for V2. The raw OpenAPI document is
available at the matching `/openapi.json` path.

## Authentication

Send the access token in one of two ways:

- As an `Authorization: Bearer <token>` header. Use this from scripts and
  other services.
- As the `access_token` cookie. The browser sends it after sign-in.

Replace `<token>` with an access token issued by the shared or master realm.

The trigger endpoint, `POST /v1.0/m8flow/events/m8flow-trigger`, is the
exception. It takes a tenant API key in the `X-M8FLOW-NATS-API-Key` header
instead of a token.

## Tenant selection

Each request works in one tenant. The backend takes the tenant from the
`m8flow_selected_tenant` cookie when it matches the token. Without the cookie,
it uses the token's tenant claim, then the `x-m8flow-tenant-id` header if the
user belongs to that tenant. When none applies, the request fails.

## Errors

Error responses have a JSON body with an error code and a message:

```json
{ "error_code": "permission_denied", "message": "..." }
```

Any response with status 400 or higher rolls back the request's database
changes.

## Sign-in endpoints

The browser uses these endpoints during sign-in. Scripts don't call them.

| Method and path | Purpose |
|---|---|
| `GET /v1.0/login` | Redirects to the Keycloak sign-in page. With `tenant=<alias>&tenant_finalization=1`, finalizes the active tenant. |
| `GET /v1.0/login_return` | Keycloak's redirect target. Exchanges the code for tokens and sets the cookies. |
| `POST /v1.0/refresh` | Refreshes the access token with the `refresh_token` cookie |
| `GET /v1.0/logout` | Clears the m8flow cookies and ends the Keycloak session |
| `GET /v1.0/m8flow/session` | The current session: user, active tenant, and session type |
| `GET /v1.0/m8flow/organization-memberships` | The tenants the user can switch to |

## Health endpoints

These endpoints need no token:

| Method and path | Returns |
|---|---|
| `GET /v1.0/healthy`, `GET /v1.0/ping` | Liveness |
| `GET /v1.0/readyz` | Readiness, for load balancers and deployment checks |
| `GET /v1.0/status` | `{"healthy": true, "ok": true, "status": "ok", "api_version": "1.0"}` when the backend is up; `/v2.0/status` returns the same health fields with `"api_version": "2.0"` |

## Permission checks

`POST /v1.0/permissions-check` answers whether the current user may call one
or more endpoints. The designer uses it to decide which actions to show.

The following request asks about two endpoints:

```json
{
  "requests_to_check": {
    "/v1.0/process-instances": ["GET", "POST"],
    "/v1.0/secrets": ["POST"]
  }
}
```

The response is similar to the following:

```json
{
  "results": {
    "/v1.0/process-instances": { "GET": true, "POST": true },
    "/v1.0/secrets": { "POST": false }
  }
}
```

## Common endpoints

The following endpoints cover the main workflow. All of them work in the
active tenant.

| Method and path | Purpose |
|---|---|
| `GET /v1.0/m8flow/process-groups` | List process groups |
| `GET /v1.0/m8flow/process-models` | List process models |
| `POST /v1.0/m8flow/process-models/<model-id>/start` | Start a process instance |
| `POST /v1.0/process-instances` | Start a process instance by model identifier in the request body |
| `GET /v1.0/m8flow/process-instances` | List process instances. `has_failed_cancel=true` keeps those whose cancel is incomplete because an undo step failed. `businessKey=<key>` keeps those with exactly that [business key](#business-keys), and `search` also matches part of a key. |
| `GET /v1.0/m8flow/process-instances/<instance-id>` | One process instance |
| `POST /v1.0/m8flow/process-instances/<instance-id>/suspend` | Suspend an instance. `resume` and `terminate` work the same way. `terminate` also accepts an instance in `error`. |
| `POST /v1.0/m8flow/process-instances/<instance-id>/cancel` | Undo the instance's completed work, then end it as `cancelled`. Optional JSON body `{"reason": "..."}`. |
| `GET /v1.0/m8flow/process-instances/<instance-id>/events` | The instance's events |
| `GET /v1.0/tasks` | Tasks the current user can work |
| `PUT /v1.0/tasks/<task-id>/claim` | Claim a task |
| `POST /v1.0/tasks/<task-id>/complete` | Complete a task with form data |
| `GET /v1.0/secrets` | List secret keys. Values are never returned. |
| `POST /v1.0/m8flow/events/m8flow-trigger` | Start a process from an external system |

Replace the following:

- `<model-id>`: the process model identifier with each `/` replaced by `:`,
  for example `billing:invoice-paid`.
- `<instance-id>`: the numeric process instance ID.
- `<task-id>`: the numeric task ID from `GET /v1.0/tasks`.

For every other endpoint and its request and response schemas, see the
interactive API reference.

## Task Review assignment

The routes below are the same on `/v1.0` and `/v2.0`.

List tasks with `GET /v1.0/m8flow/task-review`. The `assignment` filter accepts
`all`, `unassigned`, `mine`, and `team`. The `team` filter lists every open
task in the selected tenant and needs task assignment management (tenant admin
or Super Admin). The response's `can_manage_assignments` says whether the
caller has it. Task rows include the assignee display name, whether the caller
owns the task, and its claim time in UTC.

Use `POST /v1.0/m8flow/task-review/{work_item_id}/{action}` for `claim`,
`unclaim`, `reassign`, `take-over`, and `submit-claimed`. Tenant Admin and
Super Admin can assign an unclaimed task or reassign another user's claim.
Current owners must release their own claims. Use the
concrete URI and method with `permissions-check` to decide which actions to show.

`GET /v1.0/m8flow/task-review/{work_item_id}/assignees` returns the groups
and active users available to the caller. For a handoff, send the returned
`group`, `username`, and `subject`, plus an optional `comment`.
The original reviewer group remains the task's queue if the new owner releases it.

The existing `/submit` route still claims and completes in one request.
Both `/claim` and `/submit` return HTTP 409 if an eligible reviewer attempts
to claim a task already claimed by someone else.
The Designer uses `/submit-claimed` to submit an existing claim. Only the
current owner can submit a claim; an admin takes the task over first. Assignment
events appear in Task Review activity and process instance history.

## Start a process instance

Send a JSON object with `process_model_identifier`, such as
`billing/invoice-paid`, to `POST /v1.0/process-instances`. The Designer start
endpoint takes the model identifier from its path.

For a collaboration, send `bpmn_process_id` to select an executable participant
with a none start event. A BPMN participant's `processRef` must reference a
process in the same document. Use an unprefixed process ID or a prefix bound to
the document's `targetNamespace`. A black-box pool can omit the reference.

The optional `collaboration_correlation_key` is case-sensitive and preserves
leading and trailing whitespace. The core generates a key when omitted.
Leave out these two options for a single-process model.

The thin endpoint returns HTTP 201 with `id` and `status`. Collaboration
instances also include `collaboration_correlation_key` in the response.

| HTTP status | Error code | Cause |
|---|---|---|
| 400 | `validation_error` | The request body is invalid JSON, is not an object, or lacks a nonblank string `process_model_identifier` |
| 400 | `validation_error` | Invalid option value or collaboration options supplied for a single-process model |
| 400 | `collaboration_participant_required` | No participant was selected |
| 404 | `collaboration_participant_not_found` | The selected process is outside the executable participants |
| 409 | `collaboration_participant_not_startable` | The participant starts through a modeled event |
| 409 | `process_model_signal_start_required` | The published model starts through a modeled signal |
| 409 | `collaboration_core_upgrade_required` | The installed core version lacks collaboration support |
| 400 | `validation_error` or `bad_request` | The business key is not text of 1 to 255 characters |
| 400 | `business_key_conflict` | The header and the body carry different business keys |
| 409 | `duplicate_business_key` | An unfinished instance of the process already has this business key |

### Business keys

A business key is your own ID for the work, such as an order number. Send it
when you start a process, and m8flow refuses a second start for the same work.
It's optional: without a key, starting works as before.

Send the key in the `X-M8FLOW-Business-Key` header or as `businessKey` in the
JSON body. If you send both, they must match. A header can carry only ASCII
text, so send any other key in the body. These endpoints accept it:

- `POST /v1.0/process-instances`
- `POST /v1.0/m8flow/process-models/<model-id>/start`, and the same path on
  `/v2.0`
- `POST /v1.0/m8flow/events/m8flow-trigger`, and the same path on `/v2.0`

```bash
curl -X POST "http://localhost:6840/v1.0/process-instances" \
    -H "Authorization: Bearer <token>" \
    -H "Content-Type: application/json" \
    -H "X-M8FLOW-Business-Key: ORD-1001" \
    -d '{"process_model_identifier": "billing/invoice-paid"}'
```

The response repeats the key as `businessKey`. These rules apply:

- A key is text of 1 to 255 characters. Spaces around it are removed, and case
  matters.
- In a tenant, one process model can have only one unfinished instance with a
  given key, across all its versions. Other process models and other tenants can
  use the same key.
- The participants of a collaboration share a process model, so only one of them
  can have an unfinished instance with a given key. A participant started by a
  message has no key.
- The key can't be changed after the start, and the database refuses an update
  that tries to.
- The key is free again once the instance is `complete`, `terminated`, or
  `cancelled`. An instance that is suspended or in `error` still holds it.

A second start with the same key creates nothing and returns HTTP 409, naming
the instance that has the key:

```json
{
  "error_code": "duplicate_business_key",
  "message": "An active instance of billing:invoice-paid already has business key ORD-1001",
  "processInstanceId": 42,
  "status": "user_input_required"
}
```

The key protects the work only while its instance is unfinished. A process
without tasks for people can finish before you get the response, which frees the
key. So if a start times out, look for the instance before you send the start
again: `GET /v1.0/m8flow/process-instances?businessKey=ORD-1001` also lists
finished instances.

If the first steps of a new instance fail, the start returns an error but the
instance stays, in `error` or `not_started`, and holds its key. Terminate it, fix
the cause, and start again with the same key.

To see these rules at work, run the
[business key samples](../examples/business-key/README.md).

## Related pages

- [Trigger processes from external systems](../how-to/trigger-processes-with-api-keys.md)
- [About multi-tenancy and access control](../explanation/multi-tenancy-and-access.md)


## External BPMN message delivery

Call POST /v1.0/m8flow/messages/correlate with an m8flow bearer token and a
concrete active tenant. The caller needs the tenant's message.correlate
permission. The tenant-admin role grants it.

```json
{
  "messageName": "Payment received",
  "deliveryId": "payment-17-west",
  "payload": {"payment": {"caseNumber": 17, "region": "west"}}
}
```

Message names match the BPMN message declaration exactly. The model's
retrieval paths determine which payload fields participate in correlation.
Optional processDefinitionId and processInstanceId fields narrow the wait to
a stored definition or instance within the active tenant.

With a collaboration-correlation-capable core, pass
`collaborationCorrelationKey` to select the exact collaboration group, or use an
explicit `processInstanceId`. All supplied selectors must agree. Without either,
collaboration waits are ineligible and return 404. External delivery targets
existing participants waiting at a top-level intermediate message catch,
a message boundary event, or a message start in a top-level event subprocess.
Internal modeled message flows can additionally start a new collaboration
participant through its process-level message start event. External calls
cannot create new collaboration participants. The group
selector uses the same case-sensitive 1–255 character contract as collaboration
start and participates in delivery-ID conflict detection. Ordinary requests
without this selector retain their existing retry behavior.

A 200 response includes deliveryId, processInstanceId, taskGuid, deliveredAt,
and outcome. An outcome of workflow_error means the message was committed
and a later workflow step failed. Use the process instance's retry operation
to recover from that failure.

Missing or invalid request fields return 400. A 404 means no eligible catch
matches, and the sender can retry with the same delivery ID. Multiple matches
or changing the inputs of a committed delivery ID return 409. Identical
retries return the original receipt.


## Process model facts

Facts feed [conditional start events](bpmn-support.md#conditional-start-events).
Replace `/` in the model path with `:`.

POST /v1.0/m8flow/process-models/{model}/facts writes facts. It needs the same
permission as starting an instance.

```json
{"facts": {"stock_level": 40}, "key": "A1", "deliveryId": "erp-7781"}
```

Send `key` only when the model's start events declare one. Facts in one
request are evaluated together, and unchanged values do nothing. Repeating a
`deliveryId` returns the first result. The response lists the changed names
and, for each affected start event, its `action`: `queued`, `held`, `none`,
`rearmed`, `waiting_for_facts`, `skipped_active`, `refused_loop`, or `error`.
Queued starts run on the next scheduler poll.

Read endpoints, with the model's read permission:

- GET .../facts, optionally `?key=`, returns the latest values.
- GET .../facts/log returns writes newest first, with `limit` and `offset`.
- GET .../conditional-starts returns the published start events and, per key,
  the last result, last instance and last error.

A fact source reads one fact through a connector on a schedule. Managing
sources needs permission to change the model.

- PUT .../fact-sources/{fact name} with `connector` (`<connector>/<command>`),
  optional `parameters`, `valuePath`, `intervalSeconds` (at least 60), and for
  one value per key both `itemsPath` and `keyPath`. Paths are dotted, such as
  `data.items`.
- GET .../fact-sources lists sources with their last run and error.
- DELETE .../fact-sources/{fact name} stops and removes a source.

A failing source waits twice as long before each retry, up to an hour. Sources
keep polling while the model is a draft or paused; set `enabled` to `false` to
stop one without removing it. Deleting the model removes its sources and facts.

