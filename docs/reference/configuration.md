# Configuration

m8flow reads its configuration from environment variables. Compose loads them
from the `.env` file at the repository root, which you create from
[`sample.env`](../../sample.env). This page lists the variables you're most
likely to change. `sample.env` holds the complete set, with a comment on each.

For the port variables, see [Services and ports](services-and-ports.md).

## Values to replace before deploying

The sample values are for local use only. Outside local development, replace
every value in the following table:

| Variable | What it protects |
|---|---|
| `FLASK_SESSION_SECRET_KEY` | Session signing. Also the fallback key for secret encryption. The backend refuses to start without it. |
| `M8FLOW_SECRETS_ENCRYPTION_KEY` | Encryption of stored tenant secrets. Falls back to `FLASK_SESSION_SECRET_KEY` when unset. |
| `M8FLOW_KEYCLOAK_MASTER_CLIENT_SECRET` | The backend's Keycloak client secret |
| `M8FLOW_CONNECTOR_PROXY_API_KEY` | Calls from the backend to the connector proxy. Compose refuses to start without it. |
| `M8FLOW_NATS_TOKEN_SALT` | API-key hashes and trigger signatures. At least 32 characters. |
| `POSTGRES_PASSWORD`, `KEYCLOAK_DB_PASSWORD`, `KC_DB_PASSWORD` | Database access |
| `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_SUPER_ADMIN_PASSWORD` | Keycloak administration: the bootstrap admin (compose passes it to the image as `KC_BOOTSTRAP_ADMIN_PASSWORD`) and the permanent `super-admin` user. The Keycloak image refuses to start without them. |
| `MINIO_ROOT_PASSWORD` | Object storage |
| `M8FLOW_BACKEND_CELERY_FLOWER_BASIC_AUTH` | The Flower UI |

## Backend

| Variable | Default in `sample.env` | Meaning |
|---|---|---|
| `M8FLOW_BACKEND_ENV` | `local_development` | Environment name. Outside `local_development` and `unit_testing`, auth cookies are marked `Secure`. |
| `M8FLOW_BACKEND_DATABASE_URI` | `postgresql+psycopg://postgres:postgres@localhost:6843/postgres` | SQLAlchemy URI for the m8flow database. Compose sets the in-network value for containers. |
| `M8FLOW_BACKEND_UPGRADE_DB` | `true` | Run Alembic migrations at startup |
| `M8FLOW_BACKEND_LOG_LEVEL` | `INFO` | Log level |
| `M8FLOW_BACKEND_URL` | `http://localhost:6840` | Public backend URL |
| `M8FLOW_BACKEND_URL_FOR_FRONTEND` | `http://localhost:6853` | Designer URL that the backend redirects to after sign-in and sign-out |
| `M8FLOW_BACKEND_CORS_ALLOW_ORIGINS` | Local designer origins | Extra browser origins allowed to call the API with credentials, comma-separated |
| `M8FLOW_BACKEND_PERMISSIONS_FILE_ABSOLUTE_PATH` | `m8flow.yml` in the backend config | The permission policy file |
| `MULTI_TENANT_ON` | `true` | Turns the tenant selection routes on or off |
| `M8FLOW_BACKEND_WSGI_PATH_PREFIX` | Empty | Path prefix the ingress keeps in front of the API, for example `/api` |

## Storage

| Variable | Default in `sample.env` | Meaning |
|---|---|---|
| `M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR` | `./data/process_models` | Root of the process-model catalog. Each tenant gets a subfolder. |
| `M8FLOW_TEMPLATES_STORAGE_DIR` | `./data/templates` | Root of template storage |
| `M8FLOW_LOAD_SAMPLE_TEMPLATES` | `true` | Load the sample templates at startup. Skips templates that already exist. |

## Keycloak and sign-in

| Variable | Default | Meaning |
|---|---|---|
| `KEYCLOAK_HOSTNAME` | `http://localhost:6842` | Keycloak URL as browsers reach it. Keycloak also uses it as the token issuer, so it must match how users reach Keycloak. |
| `KEYCLOAK_URL`, `M8FLOW_KEYCLOAK_URL` | `http://localhost:6842` | Keycloak URL as the backend reaches it. Compose sets `http://keycloak-proxy:6842` for containers. |
| `M8FLOW_BACKEND_OPEN_ID_SERVER_URL` | `http://localhost:6842/realms/m8flow` | OpenID Connect issuer of the shared realm |
| `M8FLOW_BACKEND_OPEN_ID_CLIENT_ID` | `m8flow-backend` | The backend's Keycloak client |
| `M8FLOW_KEYCLOAK_SHARED_REALM` | `m8flow` | Realm where tenant users sign in |
| `M8FLOW_KEYCLOAK_MASTER_REALM` | `master` | Realm where platform administrators sign in |
| `M8FLOW_KEYCLOAK_DEFAULT_ORGANIZATION_ALIAS` | The shared realm name | Organization that the Keycloak bootstrap creates in the shared realm |
| `M8FLOW_APP_PUBLIC_BASE_URL` | Unset | Public app URL, when the app and Keycloak use different hosts |
| `M8FLOW_AUTH_PROVIDER` | `keycloak` | Which auth provider the backend loads. See [the auth provider guide](../auth-provider/README.md). |
| `M8FLOW_AUTH_MEMBERSHIP_CACHE_TTL_SECONDS` | Unset (off) | Seconds to cache each user's organization and group lookup from the auth provider, at most 60. Keycloak tokens name the active organization but not its groups, so with the cache off every authenticated request makes three Keycloak admin API calls (about 30–75 ms per request locally). Set it to `30` in deployed environments. A group change made directly in Keycloak then takes effect after at most that many seconds. Sign-in, tenant switch, sign-out and member changes made through m8flow refresh it immediately, but only on the backend worker that handled them. |

## Invitations and email

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_FRONTEND_BASE_URL` | `http://localhost:6853` | Designer URL used in invitation links |
| `M8FLOW_SMTP_HOST` | Unset | SMTP server for invitation emails. When unset, m8flow doesn't send email and returns the link in the API response instead. |
| `M8FLOW_SMTP_PORT`, `M8FLOW_SMTP_USERNAME`, `M8FLOW_SMTP_PASSWORD`, `M8FLOW_SMTP_FROM`, `M8FLOW_SMTP_USE_TLS` | Unset | The rest of the SMTP settings |

## Background jobs

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_BACKEND_CELERY_BROKER_URL` | `redis://redis:6379/0` | Celery broker. Read before the older `M8FLOW_CELERY_BROKER_URL`, so the worker, Flower, and the **Celery** page reach the same Redis. |
| `M8FLOW_BACKEND_CELERY_RESULT_BACKEND` | `redis://redis:6379/0` | Celery result store |
| `M8FLOW_BACKEND_CELERY_AUTOSCALE_MIN`, `M8FLOW_BACKEND_CELERY_AUTOSCALE_MAX` | `2`, `4` | Worker pool size range |
| `M8FLOW_SCHEDULER_POLL_SECONDS` | `10` | How often the scheduler looks for due timers |
| `M8FLOW_BACKEND_RUN_BACKGROUND_SCHEDULER_IN_CREATE_APP` | `true` in source setup; Compose sets `false` | Runs timer polling inside each API process. If Celery Beat owns timer polling, set this to `false` on every API replica and run exactly one Beat instance. Do not run the in-process scheduler and Beat together. |
| `M8FLOW_BACKEND_CELERY_MONITORING_ENABLED` | Follows `M8FLOW_BACKEND_CELERY_ENABLED` | Turns on the API behind the super-admin **Celery** page |
| `M8FLOW_BACKEND_CELERY_TASK_HISTORY_ENABLED` | Follows `M8FLOW_BACKEND_CELERY_MONITORING_ENABLED` | Whether workers record task history for the **Celery** page. A recording failure never fails a task. |
| `M8FLOW_BACKEND_CELERY_TASK_HISTORY_RETENTION_DAYS` | `7` | How long task-history rows are kept. `0` keeps them forever. |
| `M8FLOW_BACKEND_CELERY_CONTROL_ENABLED` | Follows `M8FLOW_BACKEND_CELERY_MONITORING_ENABLED` | Allows the **Celery** page's control actions, such as revoke, rate limits, and pool resizing. `false` makes the page read-only. |
| `M8FLOW_BACKEND_CELERY_WORKER_STATE_DB` | Unset. Compose sets `/var/lib/m8flow/celery/worker.state` on the `celery_worker_state` volume. | File where a worker saves revoked task IDs when it stops, so a restart doesn't run a revoked task. Two workers must never share a file. With more than one worker, put `%h` in the path, such as `/var/lib/m8flow/celery/%h.state`: Celery replaces it with each worker's host name. Give each worker a stable host name, such as a Kubernetes StatefulSet pod name, so its file survives a restart. Celery still drops a revoke after 3 hours by default. |

## Connectors and secrets

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_BACKEND_CONNECTOR_PROXY_URL` | `http://localhost:6844` | Connector proxy URL. Compose sets the in-network value. |
| `M8FLOW_CONNECTOR_PROXY_API_KEY` | A local value | Shared key, sent as `X-M8FLOW-Connector-Proxy-Key` |
| `NW_ALLOWED_CONNECTORS` | Set in Compose | Connectors that `m8flow-node-wire-proxy` allows |
| `M8FLOW_SECRET_BACKEND_KIND` | `database` | Where tenant secrets live: `database` (encrypted in PostgreSQL) or `vault` (HashiCorp Vault KV v2) |
| `VAULT_ADDR`, `VAULT_NAMESPACE`, `VAULT_CACERT` | Unset | Vault connection settings, when the backend kind is `vault` |

## NATS triggers

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_NATS_ENABLED` | `false` | Turns on NATS triggers |
| `M8FLOW_NATS_URL` | `nats://admin:admin@localhost:6845` | NATS server URL |
| `M8FLOW_NATS_TOKEN_SALT` | A placeholder | Secret for API-key hashes and trigger signatures. Shared by the backend and the consumer. |
| `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` | `300` | Oldest signed trigger the consumer accepts |
| `M8FLOW_NATS_DEDUP_TTL` | `86400` | How long, in seconds, the consumer remembers an event ID to drop duplicates |
| `M8FLOW_NATS_MONITORING_ENABLED` | Follows `M8FLOW_NATS_ENABLED` | Turns on the API behind the super-admin **NATS** page. `sample.env` sets it to `false`. |
| `M8FLOW_NATS_MESSAGE_INSPECTION_ENABLED` | `false` | Lets the **NATS** page read raw message payloads. Payloads carry tenant business data. |
| `M8FLOW_NATS_AUDIT_RETENTION_DAYS` | `90` | How long event-audit rows are kept. `0` keeps them forever. |
| `M8FLOW_NATS_BROKER_METRICS_INTERVAL_SECONDS` | `20` | How often the consumer polls the broker for the Grafana NATS dashboards |

### External form email settings

The NATS notification worker emails external form links with SMTP settings
that each tenant stores as configuration variables, not as environment
variables. To set them the first time, open **Setup** >
**Configuration variables** and click **Configure NATS**. The page saves each
setting as a sensitive configuration variable, so its value goes to the secret
provider (Vault when enabled). After that, edit them like any other variable.
They are separate from the `SMTP_*` settings of the email connector.

| Variable | Required | Meaning |
|---|---|---|
| `NATS_SMTP_HOST` | Yes | SMTP server host |
| `NATS_SMTP_FROM_EMAIL` | Yes | Sender address |
| `NATS_SMTP_PORT` | No | SMTP server port |
| `NATS_SMTP_USERNAME`, `NATS_SMTP_PASSWORD` | No | SMTP sign-in |
| `NATS_SMTP_STARTTLS`, `NATS_SMTP_SSL` | No | `true` or `false` |

For tenants set up earlier, the worker still reads a tenant secret with the
same name when no configuration variable exists.

When a required setting is missing or can't be read, the worker holds the
tenant's emails instead of retrying them. The **Configuration variables** page
then shows a notice that names each missing variable. The emails go out on the
next sweep after you save the settings.

## MCP server

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_MCP_SERVER_URL` | Empty | Browser-reachable MCP endpoint, ending in `/mcp`. Empty hides **MCP Connection**. |
| `M8FLOW_MCP_SERVER_INTERNAL_URL` | Empty | Local Docker only: the MCP URL as the backend container reaches it |

[Set up the MCP server and MCP Tools](../how-to/set-up-mcp-tools.md) explains
the full setup.

## Designer build settings

The designer reads these values when its image is built, not when it runs.
Rebuild the `m8flow-designer` image after you change them.

| Variable | Default | Meaning |
|---|---|---|
| `M8FLOW_FRONTEND_BACKEND_BASE_URL` | `http://localhost:6840` | Backend URL the browser uses for sign-in and sign-out. Becomes `VITE_BACKEND_BASE_URL`. |
| `M8FLOW_API_VERSION` | `1.0` | API version prefix baked into the designer build. Currently supported values are `1.0` and `2.0`; existing deployments keep V1 unless they opt into another version. Becomes `VITE_API_VERSION`. |
| `M8FLOW_MCP_SERVER_URL` | Empty | Becomes `VITE_MCP_SERVER_URL`. A designer-only build can pass a same-host path such as `/mcp`; the MCP Connection page adds the browser's host. The backend still needs an absolute URL. |
| `M8FLOW_CELERY_FLOWER_URL` | Empty | No longer used by the designer: **System** > **Celery** is m8flow's own page. |

At run time, the designer container forwards the configured `/v{version}` API
prefix to `BACKEND_BASE_URL`, which Compose sets to the backend's in-network
address. The default version is `1.0` for existing deployments.

## Observability

| Variable | Default | Meaning |
|---|---|---|
| `OTEL_SDK_DISABLED` | `true` | Set to `false` to send logs, metrics, and traces |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://m8flow-alloy:4317` | Where to send OpenTelemetry data |
| `M8FLOW_SQL_SLOW_MS` | `100` | Threshold for `sql query slow` log lines. `0` logs every statement and `off` turns the lines off. |

## Upgrading from `SPIFFWORKFLOW_BACKEND_*` names

The backend reads only `M8FLOW_*` names. It no longer copies or falls back to
`SPIFFWORKFLOW_BACKEND_*` variables, and it ignores any that are still set. Before
upgrading, rename each `SPIFFWORKFLOW_BACKEND_<NAME>` in your `.env`, Compose
overrides, Helm values, or deployment secrets to `M8FLOW_BACKEND_<NAME>`. The
ones that change behavior if left unrenamed:

| Old name | New name |
|---|---|
| `SPIFFWORKFLOW_BACKEND_ENV` | `M8FLOW_BACKEND_ENV` |
| `SPIFFWORKFLOW_BACKEND_URL` | `M8FLOW_BACKEND_URL` |
| `SPIFFWORKFLOW_BACKEND_URL_FOR_FRONTEND` | `M8FLOW_BACKEND_URL_FOR_FRONTEND` |
| `SPIFFWORKFLOW_BACKEND_WSGI_PATH_PREFIX` | `M8FLOW_BACKEND_WSGI_PATH_PREFIX` |
| `SPIFFWORKFLOW_BACKEND_CORS_ALLOW_ORIGINS` | `M8FLOW_BACKEND_CORS_ALLOW_ORIGINS` |
| `SPIFFWORKFLOW_BACKEND_CELERY_BROKER_URL` | `M8FLOW_BACKEND_CELERY_BROKER_URL` |
| `SPIFFWORKFLOW_BACKEND_CONNECTOR_PROXY_URL` | `M8FLOW_BACKEND_CONNECTOR_PROXY_URL` |
| `SPIFFWORKFLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR` | `M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR` |

A deployment that already sets only the `M8FLOW_BACKEND_*` names needs no change.

## Related pages

- [Services and ports](services-and-ports.md)
- [Enable logs, metrics, and traces](../how-to/enable-observability.md)
