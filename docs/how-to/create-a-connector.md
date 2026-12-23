# Create a connector with node-wire

Add a connector to m8flow so that service tasks can call a system that no
existing connector covers. A connector is a small Python package built on
`node-wire-runtime`. You build it as a wheel, install it in
`m8flow-node-wire-proxy`, and register it in the proxy and the backend.

This page builds an Airtable connector with two actions: list the records in a
table, and create a record. To adapt it, replace the names and the API calls
with your own. If one HTTP request from a process is all you need, use the
built-in HTTP connector instead, as described in
[Call an external service from a process](call-external-services.md).

<p align="center">
  <img src="../images/connector-parts.svg" width="900"
       alt="A service task passes through the backend, proxy catalog, proxy gateway, and connector wheel to the API; you add one part at each stage.">
</p>

The backend fills in the credentials from a connector profile. The proxy
catalog maps the command to a connector and drops undeclared parameters. The
gateway loads the connector if the allowlist names it. The connector then
validates the input and calls the external API.

## Prerequisites

You need the following:

- A clone of the m8flow repository, with a `.env` file. See the
  [quick start](../tutorials/quick-start.md).
- Docker with Compose v2. The proxy image supports `linux/amd64` only, so
  Docker emulates it on Apple Silicon.
- `uv`, to test and build the package.
- An account and an API token for the system you connect to.

## Choose the names

The same connector has a different name in each layer, and the names must match
exactly. Choose them before you write code:

| Name | Example | Used in |
|---|---|---|
| Catalog key | `airtable` | Service tasks, connector profiles, and the backend |
| Connector ID | `m8flow_airtable` | The connector class and `NW_ALLOWED_CONNECTORS` |
| Python package | `node_wire_m8flow_airtable` | The wheel and the gateway loader |
| Command | `CreateRecord` | The designer, which shows it as **Create Record** |
| Action | `create_record` | The connector class |

## Write the connector package

Keep the package in its own folder outside the m8flow repository. m8flow stores
only the built wheel.

To write the package, follow these steps:

1. Next to your m8flow clone, create the folders and an empty `__init__.py`:

   ```bash
   mkdir -p node-wire-m8flow-airtable/src/node_wire_m8flow_airtable
   mkdir -p node-wire-m8flow-airtable/tests
   cd node-wire-m8flow-airtable
   touch src/node_wire_m8flow_airtable/__init__.py
   ```

2. Create `pyproject.toml`. The entry point tells node-wire which module holds
   the connector:

   ```toml
   [project]
   name = "node-wire-m8flow-airtable"
   version = "0.1.0"
   description = "Node Wire connector for Airtable records (m8flow contract)"
   requires-python = ">=3.11"
   license = "Apache-2.0"
   dependencies = [
       "node-wire-runtime>=1.1.0,<2",
       "httpx[http2]>=0.27.0,<0.28.0",
   ]

   [project.entry-points."node_wire.connectors"]
   m8flow_airtable = "node_wire_m8flow_airtable.logic"

   [dependency-groups]
   dev = ["pytest>=8.0", "pytest-asyncio>=1.0"]

   [build-system]
   requires = ["setuptools>=77"]
   build-backend = "setuptools.build_meta"

   [tool.setuptools.packages.find]
   where = ["src"]

   [tool.pytest.ini_options]
   asyncio_mode = "auto"
   asyncio_default_fixture_loop_scope = "function"
   ```

   Keep `httpx` in the 0.27 series, because the node-wire wheels in the proxy
   require it.

3. Create `src/node_wire_m8flow_airtable/schema.py`, with one input model for
   each action:

   ```python
   from __future__ import annotations

   from typing import Any, Literal

   from pydantic import BaseModel, ConfigDict, Field, Json, SecretStr


   class AirtableInput(BaseModel):
       model_config = ConfigDict(extra="forbid")

       token: SecretStr
       base_id: str = Field(pattern=r"^app[A-Za-z0-9]+$")
       table_name: str = Field(min_length=1)


   class ListRecordsInput(AirtableInput):
       action: Literal["list_records"]
       max_records: int = Field(100, ge=1, le=100)


   class CreateRecordInput(AirtableInput):
       action: Literal["create_record"]
       fields: dict[str, Any] | Json[dict[str, Any]]


   class AirtableOutput(BaseModel):
       result: dict[str, Any]
   ```

   The `action` value selects the model. Credentials are ordinary parameters,
   because the backend sends them with each call. `SecretStr` keeps the token
   out of logs.

4. Create `src/node_wire_m8flow_airtable/logic.py`, with one `@nw_action`
   method for each action:

   ```python
   from __future__ import annotations

   import os
   from typing import Any, ClassVar
   from urllib.parse import quote

   import httpx
   from node_wire_runtime import BaseConnector, ErrorCategory, nw_action

   from .schema import AirtableInput, AirtableOutput, CreateRecordInput, ListRecordsInput

   _API_URL = "https://api.airtable.com/v0"


   class AirtableAuthError(Exception):
       """Airtable rejected the token, or the token lacks access."""


   class AirtableRateLimitError(Exception):
       """Airtable refused the request because of its rate limit."""


   class AirtableRequestError(Exception):
       """Airtable refused the request for any other reason."""


   class AirtableConnector(BaseConnector):
       connector_id = "m8flow_airtable"
       output_model = AirtableOutput
       error_map: ClassVar[dict[type[BaseException], tuple[ErrorCategory, str]]] = {
           AirtableAuthError: (ErrorCategory.AUTH, "AIRTABLE_AUTH"),
           AirtableRateLimitError: (ErrorCategory.RETRYABLE, "AIRTABLE_RATE_LIMIT"),
           AirtableRequestError: (ErrorCategory.BUSINESS, "AIRTABLE_REQUEST"),
           httpx.ConnectError: (ErrorCategory.RETRYABLE, "AIRTABLE_UNREACHABLE"),
           httpx.RequestError: (ErrorCategory.FATAL, "AIRTABLE_NO_RESPONSE"),
       }

       @nw_action("list_records")
       async def list_records(self, params: ListRecordsInput, *, trace_id: str) -> AirtableOutput:
           return await self._call("GET", params, query={"maxRecords": params.max_records})

       @nw_action("create_record")
       async def create_record(self, params: CreateRecordInput, *, trace_id: str) -> AirtableOutput:
           return await self._call("POST", params, body={"fields": params.fields})

       async def _call(
           self,
           method: str,
           params: AirtableInput,
           *,
           query: dict[str, Any] | None = None,
           body: dict[str, Any] | None = None,
       ) -> AirtableOutput:
           url = f"{_API_URL}/{params.base_id}/{quote(params.table_name, safe='')}"
           headers = {"Authorization": f"Bearer {params.token.get_secret_value()}"}
           timeout = float(os.getenv("NW_TIMEOUT", "30"))
           async with httpx.AsyncClient(timeout=timeout) as client:
               response = await client.request(method, url, headers=headers, params=query, json=body)

           if response.status_code in (401, 403):
               raise AirtableAuthError("Airtable rejected the token or its permissions.")
           if response.status_code == 429:
               raise AirtableRateLimitError("Airtable rate limit reached.")
           if response.is_error:
               raise AirtableRequestError(f"Airtable returned HTTP {response.status_code}: {response.text}")
           return AirtableOutput(result=response.json())
   ```

Don't read credentials from `self.secret_provider`. The proxy creates
connectors without a secret provider, so that call raises an error.

Keep the API host fixed in the code, as this example does. A host that comes
from a task parameter lets a process author send requests to your internal
network.

### Choose error categories

`error_map` decides what happens when a call fails. The proxy turns each
category into the `http_status` that the service task receives:

| Category | `http_status` | Retried | Use for |
|---|---|---|---|
| `RETRYABLE` | 503 | Yes, up to three attempts in total | Failures where the API didn't run the request |
| `AUTH` | 401 | No | A rejected token or missing permission |
| `BUSINESS` | 400 | No | A request the API refused |
| `FATAL` | 500 | No | Everything else |

Don't mark a lost response as `RETRYABLE` for an action that writes data. The
API may have already run the request, so a retry can create the record twice.
The example maps `httpx.RequestError` to `FATAL` for this reason.

## Test and build the wheel

To test and build the package, follow these steps:

1. Create `tests/test_airtable.py`. These tests replace the network with a
   mock, so they need no Airtable account:

   ```python
   import json

   import httpx
   import pytest

   from node_wire_m8flow_airtable import logic

   BASE = {"token": "test-token", "base_id": "appTest123", "table_name": "Leads 2026"}


   @pytest.fixture
   def airtable(monkeypatch):
       """Answer every request with `reply` and record what was sent."""
       sent = []
       reply = {"status": 200, "json": {"id": "rec1"}}

       def handler(request):
           sent.append(request)
           return httpx.Response(reply["status"], json=reply["json"])

       real_client = httpx.AsyncClient
       monkeypatch.setattr(
           logic.httpx,
           "AsyncClient",
           lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
       )
       return sent, reply


   async def run(**payload):
       return await logic.AirtableConnector().run({**BASE, **payload})


   async def test_create_record_sends_the_fields_once(airtable):
       sent, _ = airtable
       response = await run(action="create_record", fields='{"Name": "Ada"}')
       assert response.success, response.message
       assert response.data == {"result": {"id": "rec1"}}
       assert len(sent) == 1
       assert sent[0].url.raw_path == b"/v0/appTest123/Leads%202026"
       assert sent[0].headers["authorization"] == "Bearer test-token"
       assert json.loads(sent[0].read()) == {"fields": {"Name": "Ada"}}


   async def test_a_rejected_token_is_an_auth_error(airtable):
       _, reply = airtable
       reply["status"] = 401
       response = await run(action="list_records")
       assert (response.success, response.error_code) == (False, "AIRTABLE_AUTH")
       assert response.error_category == "AUTH"
       assert "test-token" not in response.message


   async def test_an_unknown_parameter_is_rejected(airtable):
       sent, _ = airtable
       response = await run(action="list_records", tabel="Leads")
       assert response.error_code == "VALIDATION_ERROR"
       assert sent == []
   ```

2. Run the tests on Python 3.12, the version the proxy uses:

   ```bash
   uv run --python 3.12 pytest -q
   ```

3. Build the wheel:

   ```bash
   uv build --wheel
   ```

The wheel is `dist/node_wire_m8flow_airtable-0.1.0-py3-none-any.whl`.

## Add the wheel to the proxy

Run the commands in the rest of this page from the root of your m8flow clone.

To add the wheel, follow these steps:

1. Copy the wheel into the proxy:

   ```bash
   cp ../node-wire-m8flow-airtable/dist/*.whl \
       m8flow-node-wire-proxy/vendor/wheels/
   ```

2. In `m8flow-node-wire-proxy/pyproject.toml`, add the package to
   `dependencies`:

   ```toml
   "node-wire-m8flow-airtable==0.1.0; python_version == '3.12' and sys_platform == 'linux' and platform_machine == 'x86_64'",
   ```

3. In the same file, add the wheel's path under `[tool.uv.sources]`:

   ```toml
   node-wire-m8flow-airtable = { path = "vendor/wheels/node_wire_m8flow_airtable-0.1.0-py3-none-any.whl", marker = "python_version == '3.12' and sys_platform == 'linux' and platform_machine == 'x86_64'" }
   ```

4. Update the lock file, with the `uv` version that the image uses:

   ```bash
   (cd m8flow-node-wire-proxy && uvx uv@0.11.1 lock)
   ```

5. Stage the wheel for your commit. Git ignores `*.whl` files in this folder,
   so you need `-f`:

   ```bash
   git add -f m8flow-node-wire-proxy/vendor/wheels/node_wire_m8flow_airtable-*.whl
   ```

> [!CAUTION]
> `bin/stage-node-wire-wheels.sh` deletes every wheel in `vendor/wheels/` and
> copies back only the packages it lists. If you run it, copy your wheel into
> the folder again.

## Register the connector in the proxy

To register the connector, follow these steps:

1. In `m8flow-node-wire-proxy/src/m8flow_node_wire_proxy/catalog.py`, add the
   catalog key to `M8FLOW_CONNECTOR_IDS`:

   ```python
   "airtable": "m8flow_airtable",
   ```

2. In the same file, define the shared parameters before `M8FLOW_COMMANDS`:

   ```python
   _AIRTABLE_TABLE: list[_PARAM] = [
       _p("token", "str", True),
       _p("base_id", "str", True),
       _p("table_name", "str", True),
   ]
   ```

3. Add the commands to `M8FLOW_COMMANDS`:

   ```python
   {"id": "airtable/ListRecords", "parameters": [*_AIRTABLE_TABLE, _p("max_records", "int")]},
   {"id": "airtable/CreateRecord", "parameters": [*_AIRTABLE_TABLE, _p("fields", "any", True)]},
   ```

   Declare every field of the input model except `action`. The proxy drops a
   parameter that isn't declared here, without an error.

4. Map each command to its action in `M8FLOW_ACTIONS`:

   ```python
   "airtable/ListRecords": "list_records",
   "airtable/CreateRecord": "create_record",
   ```

5. In `m8flow-node-wire-proxy/src/m8flow_node_wire_proxy/node_wire_gateway.py`,
   add the module to `loaders`:

   ```python
   "m8flow_airtable": lambda: importlib.import_module("node_wire_m8flow_airtable.logic"),
   ```

6. Add `m8flow_airtable` to the allowlist in each of these places:

   - `_DEFAULT_ALLOWED_CONNECTORS` in `node_wire_gateway.py`
   - `NW_ALLOWED_CONNECTORS` in `m8flow-node-wire-proxy/Dockerfile`
   - `NW_ALLOWED_CONNECTORS` in `docker/m8flow-docker-compose.yml`

If a deployment sets its own `NW_ALLOWED_CONNECTORS`, add the connector ID
there too.

## Add the connector to the backend

The backend needs a display name for the **Connectors** page and a template for
the connector's profiles.

To add them, follow these steps:

1. In `m8flow-backend/src/m8flow_backend/routes/connectors_controller.py`, add
   an entry to `CONNECTOR_METADATA`:

   ```python
   "airtable": {
       "name": "Airtable",
       "description": "List and create Airtable records",
       "icon": "database",
       "docsUrl": _CONNECTOR_DOCS_BASE,
       "supportsProfiles": True,
   },
   ```

2. In `m8flow-backend/src/m8flow_backend/connectors/m8flow_templates.py`, add a
   template before `M8FLOW_DESCRIPTORS`:

   ```python
   def airtable_descriptor() -> dict[str, Any]:
       return {
           "id": "airtable",
           "definitionId": "m8flow.airtable.v1",
           "name": "Airtable",
           "description": "List and create Airtable records",
           "category": "productivity",
           "icon": "database",
           "docsUrl": _DOCS_BASE,
           "supportsProfiles": True,
           "groups": _AUTH_GROUP,
           "profileFields": [
               _secret(
                   "token",
                   "Personal access token",
                   help_text="Create a token in Airtable's developer hub.",
               ),
           ],
           "taskFields": [
               _task("base_id", "Base ID", required=True, example="appXXXXXXXXXXXXXX"),
               _task("table_name", "Table Name", required=True),
               _task("max_records", "Maximum Records", field_type="number"),
               _task("fields", "Fields (JSON)", field_type="textarea"),
           ],
       }
   ```

   Put credentials in `profileFields` and everything else in `taskFields`. Each
   field ID must equal a parameter name in the proxy catalog, and a field can't
   be in both lists.

3. Add `airtable_descriptor()` to the `M8FLOW_DESCRIPTORS` tuple.

4. In
   `m8flow-backend/tests/unit/m8flow_backend/routes/test_connectors_controller.py`,
   add `"airtable"` to `_PROXY_CONNECTOR_KEYS`.

5. In the same file, add the parameter names to the `accepted` dictionary in
   `test_every_template_field_is_a_parameter_the_proxy_accepts`:

   ```python
   "airtable": {"token", "base_id", "table_name", "max_records", "fields"},
   ```

## Check the connector

To check the connector before you use it in a process, follow these steps:

1. Build the proxy image. The build loads every connector in the catalog, so it
   fails if yours is missing or can't be imported:

   ```bash
   docker build --platform linux/amd64 \
       -f m8flow-node-wire-proxy/Dockerfile \
       -t m8flow/m8flow-node-wire-proxy .
   ```

2. Run the proxy tests inside the image:

   ```bash
   docker run --rm --platform linux/amd64 --user root \
       -v "$PWD/m8flow-node-wire-proxy/tests:/app/tests:ro" \
       m8flow/m8flow-node-wire-proxy \
       sh -c "pip install -q pytest pytest-asyncio && python -m pytest -q tests"
   ```

3. Run the backend connector tests:

   ```bash
   (cd m8flow-backend && uv sync --group dev && uv run pytest -q \
       tests/unit/m8flow_backend/routes/test_connectors_controller.py \
       tests/unit/m8flow_backend/test_connector_profile_templates.py)
   ```

4. Rebuild and restart the stack:

   ```bash
   docker compose --env-file .env \
       -f docker/m8flow-docker-compose.yml up -d --build
   ```

5. Call the connector through the proxy with an invalid base ID:

   ```bash
   curl -s http://localhost:6844/v1/do/airtable/ListRecords \
       -H "X-M8FLOW-Connector-Proxy-Key: <proxy-api-key>" \
       -H "Content-Type: application/json" \
       -d '{"token": "x", "base_id": "bad", "table_name": "Leads"}'
   ```

   Replace `<proxy-api-key>` with the value of `M8FLOW_CONNECTOR_PROXY_API_KEY`
   in `.env`.

The proxy answers with HTTP 200 even when the connector fails, and reports the
failure in `error`. This response shows that the proxy loaded your connector
and that its validation ran:

```json
{
  "command_response": {
    "body": {},
    "mimetype": "application/json",
    "http_status": 400
  },
  "error": {
    "error_code": "VALIDATION_ERROR",
    "message": "Input validation failed; please check the request payload. (list_records.base_id: String should match pattern '^app[A-Za-z0-9]+$')"
  },
  "command_response_version": 2
}
```

## Use the connector in a process

In the designer, open **Connectors**. The Airtable card lists **List Records**
and **Create Record**. Create a profile that holds the token, then select
`airtable/CreateRecord` in a service task. For the steps, see
[Create a connector profile](call-external-services.md#create-a-connector-profile)
and [Configure the service task](call-external-services.md#configure-the-service-task).

## Troubleshooting

The following table lists common problems with a connector:

| Symptom | Cause | Fix |
|---|---|---|
| `ConnectorUnavailable` | The connector ID isn't in `NW_ALLOWED_CONNECTORS`, or the wheel isn't installed | Check all three allowlist entries, then rebuild the image |
| `UnknownCommand` | The command isn't in `M8FLOW_ACTIONS` | Add the mapping in `catalog.py` |
| `VALIDATION_ERROR` for a value the task does set | The parameter isn't declared in the catalog, so the proxy dropped it | Add it to the command's `parameters` |
| An authentication error although the profile is correct | The profile field ID differs from the parameter name, so the backend never sent it | Use the same name in the template and the catalog |
| The image build fails at `uv sync --frozen` | `uv.lock` doesn't match `pyproject.toml` or the wheel | Run `uvx uv@0.11.1 lock` again |

When you change the connector, raise its `version`, rebuild the wheel, and
update the version in both `pyproject.toml` entries of the proxy. Then update
the lock file and delete the old wheel.

## Related pages

- [Call an external service from a process](call-external-services.md)
- [About process execution](../explanation/process-execution.md#service-tasks)
- [Develop and test m8flow](develop-and-test.md)
- [node-wire guide to building connectors](https://github.com/AOT-Technologies/node-wire/blob/main/docs/connectors-build.md)
