# M8Flow Docker

This directory contains the Docker setup for running M8Flow: Compose files, Dockerfiles for app services, and the Keycloak reverse-proxy config.

**Environment variables:** Full meanings and examples live in [Configuration](../docs/reference/configuration.md). This README only adds Docker Compose-specific behavior; do not duplicate the env reference here.

---

## File reference

| File | Purpose |
|------|--------|
| **m8flow-docker-compose.yml** | Main stack: Postgres, Keycloak, Redis, MinIO, backend, designer UI, and optional init jobs. |
| **m8flow-docker-compose.vault.yml** | Opt-in local Vault runtime settings for the backend and workers; include with the `vault` profile. |
| **m8flow-docker-compose.prod.yml** | Override for production: Keycloak `start`, backend `prod` build target, `linux/amd64` platform. |
| **m8flow.backend.Dockerfile** | Builds the Python backend (SpiffWorkflow + m8flow extensions). Stages: `builder`, `prod`, `dev` (default). |
| **m8flow.keycloak.Dockerfile** | Builds Keycloak 26 with the realm-info-mapper provider and baked-in realm imports. |
| **nginx-keycloak-proxy.conf** | Nginx config for the keycloak-proxy service: listen **6842** (container), proxy to keycloak:8080. |
| **minio.local-dev.docker-compose.yml** | Standalone MinIO for local dev (host ports `${MINIO_LOCAL_DEV_API_PORT:-16846}` / `${MINIO_LOCAL_DEV_CONSOLE_PORT:-16847}`, mounts local BPMN/templates dirs). |
| **m8flow-nats-docker-compose.yml** | NATS infrastructure: NATS server (with JetStream) and its monitoring endpoints. |
| **vault/** | Local-development-only Vault config, bootstrap, policies, and demo seed tooling. See [Local Vault development](../docs/vault-local-development.md). |

---

## Containers (m8flow-docker-compose.yml)

### Infrastructure

| Service | Image | Purpose | Ports | Configuration |
|---------|-------|---------|-------|----------------|
| **m8flow-db** | m8flow-postgres:15.19 (Debian/glibc) | Main app database (SpiffWorkflow + m8flow tables). | `${POSTGRES_HOST_PORT:-6843}` -> 5432 | `POSTGRES_*` from `.env`. `pg_stat_statements` + slow-query logging (`log_min_duration_statement=250`). Healthcheck: `pg_isready`. Data: volume `db-data`. |
| **keycloak-db** | m8flow-postgres:15.19 (Debian/glibc) | Keycloak's database. | (internal) | `KEYCLOAK_DB_NAME/USER/PASSWORD` (default keycloak/keycloak). Data: volume `keycloak-db-data`. |
| **keycloak** | Built (m8flow.keycloak.Dockerfile) | IdP: auth, shared realm, admin realm, and realm-info-mapper support. | `${KEYCLOAK_MGMT_PORT:-6849}` -> 9000 (management) | `KEYCLOAK_ADMIN*`, `KC_DB_*`, `KC_HTTP_PORT` (8080), `KC_HOSTNAME` (user-facing URL). Dev: `start-dev --import-realm`; prod override uses `start --import-realm`. Realms imported from image. Runs as user `keycloak`. |
| **keycloak-proxy** | nginx:alpine | Reverse proxy so browser and backend use one URL for Keycloak. | `${KEYCLOAK_PROXY_PORT:-6842}` -> 6842 | Uses `nginx-keycloak-proxy.conf`: listen 6842, `proxy_pass` to keycloak:8080. |
| **keycloak-init** | m8flow-keycloak (same image) | One-off: wait for Keycloak, then set `sslRequired=NONE`, enforce shared-realm org policy, and ensure the default shared-realm organization exists. | - | Depends on keycloak. `restart: "no"`. |
| **redis** | redis:6-alpine | Celery broker/result backend (optional). | 6379 -> 6379 | Persistence: `redis-data`. |
| **minio** | bitnamilegacy/minio (pinned) | S3-compatible object store for process models and templates. | 9000, 9001 (console) | `MINIO_ROOT_USER/PASSWORD` from `.env`. Data: volume `minio_data`. |

### Init jobs (profile `init`)

| Service | Image | Purpose | Configuration |
|---------|-------|---------|----------------|
| **minio-mc-init** | bitnamilegacy/minio-client | One-off: create MinIO buckets (via `minio_mc_init.sh`). | Mounts script from `docker/minio_mc_init.sh`. |
| **process-models-sync** | rclone/rclone | One-off: sync process models into MinIO (uses `process_models_sync.sh`, `rclone.conf`). | Uses volume `process_models_cache`. |
| **templates-sync** | rclone/rclone | One-off: sync templates into MinIO (uses `templates_sync.sh`, `rclone.conf`). | Uses volume `templates_cache`. |

Run with: `docker compose --env-file .env --profile init -f docker/m8flow-docker-compose.yml up -d --build`.

### Local Vault (profiles `vault` and `vault-demo`)

The optional local Vault server and demo bootstrap are development-only. The backend starts independently while `vault-demo` initializes Vault and creates its broker credentials. `vault-seed` waits for bootstrap to complete and for the backend container to start, then polls the backend health endpoint itself for up to 10 minutes. That poll confirms migrations have completed and gives the seed job a useful timeout diagnostic instead of leaving it blocked on Compose's `service_healthy` dependency. Once healthy, it inserts demo values into the tenant-scoped named configuration-variable catalog. Ordinary values stay in the database; sensitive values are stored in Vault. Production Vault settings are supplied by deployment-specific configuration. See [Local Vault development](../docs/vault-local-development.md) for setup and reset details.

### App services

| Service | Build | Purpose | Ports | Configuration |
|---------|-------|---------|-------|----------------|
| **m8flow-backend** | m8flow.backend.Dockerfile | Flask/uvicorn API (SpiffWorkflow + m8flow extensions). Runs migrations on startup. | `${M8FLOW_BACKEND_PORT:-6840}` -> `${M8FLOW_BACKEND_PORT:-6840}` | DB: `m8flow-db`. Keycloak: `keycloak-proxy:6842`. Redis/Celery, MinIO URLs set for Docker. BPMN/templates dirs: volumes `process_models_cache`, `templates_cache` at `/app/data/process_models`, `/app/data/templates`. Entrypoint chowns those dirs then runs app as user `app` (UID 1000). Default build target: `dev`; prod override uses target `prod`. |
| **m8flow-designer** | m8flow.designer.Dockerfile | Nginx serving the built Vite/React designer app, the primary UI. | `${M8FLOW_FRONTEND_PORT:-6853}` -> 8080 | `VITE_BACKEND_BASE_URL` and `VITE_API_VERSION` are baked in at build time. Set `M8FLOW_API_VERSION=2.0` to build a V2-configured UI; it defaults to `1.0` for existing deployments. At runtime `BACKEND_BASE_URL` is the in-network target for the same-origin versioned API proxy. Listens on 8080. |

### Timer starts and scheduler ownership

Published BPMN models with timer start events are scheduled automatically by
`m8flow-core`; no manual process start is required. Draft and paused models do
not keep pending timer-start jobs. Publishing synchronizes the schedule from
the model's current primary BPMN, while pausing or moving a model back to draft
removes pending start and occurrence jobs. The Compose stack runs one
`m8flow-celery-beat` poller. In other deployments, run one effective Beat
poller against the shared database and set
`M8FLOW_BACKEND_RUN_BACKGROUND_SCHEDULER_IN_CREATE_APP=false` on API and worker
processes so no second scheduler loop competes with Beat. Core persists timer
occurrences separately from process execution, so a slow or failed instance
does not delay later occurrences.

---

## Dockerfiles (summary)

### m8flow.python-base.Dockerfile

- Shared prebuilt base image (`docker.io/m8flow/m8flow-python-base:ubuntu24.04-py3.12`) carrying the OS toolchain (build-essential, libpq/mysql dev headers, gosu, git/curl/ssl) + Python 3.12 + pinned `uv`. Consumed by `m8flow.backend.Dockerfile` via the `PYTHON_BASE` build arg so service builds don't reinstall the toolchain every time. Built/pushed by `.github/workflows/build-base-image.yml`. The workflow file documents the tagging and rebuild process.

### m8flow.backend.Dockerfile

All three stages start `FROM ${PYTHON_BASE}` (the shared base above), so the OS toolchain and `uv` are inherited rather than reinstalled.

- **builder:** copies `spiffworkflow-backend` + `spiff-arena-common` + `m8flow-backend`, creates `/opt/venv`, installs backend editable. Used only for `prod`.
- **prod:** Copies venv + app from builder. Creates user `app` (1000:1000). Entrypoint: chown `/app/data/process_models` and `/app/data/templates`, then `gosu app` to run CMD.
- **dev (default):** Full repo, editable install (`uv pip install --system`), then purges build-essential and CVE-prone packages from the final image. Same entrypoint and `app` user so volume permissions match prod.

### m8flow.keycloak.Dockerfile

- **builder:** Eclipse Temurin 17 JDK, Maven 3.9.9. Builds `keycloak-extensions/realm-info-mapper` JAR.
- **Final:** `quay.io/keycloak/keycloak:26.8.2-1`. Copies JAR to `/opt/keycloak/providers/`, realm JSONs to `/opt/keycloak/data/import/`. Runs as `keycloak`. Health and feature flags set for dev/prod use.

---

## nginx-keycloak-proxy.conf

Used by the **keycloak-proxy** service. Listens on port **6842** inside the container and proxies all traffic to **keycloak:8080**. Host mapping is `${KEYCLOAK_PROXY_PORT:-6842}:6842`. Users and the backend use `http://<host>:<KEYCLOAK_PROXY_PORT>` on the host; inside Compose the backend uses `KEYCLOAK_URL` / `M8FLOW_KEYCLOAK_URL` -> `http://keycloak-proxy:6842`.

---

## minio.local-dev.docker-compose.yml

Standalone MinIO for local development when not using the full stack:

- Ports **`${MINIO_LOCAL_DEV_API_PORT:-16846}`** (API) and **`${MINIO_LOCAL_DEV_CONSOLE_PORT:-16847}`** (console) to avoid clashing with the main stack's MinIO host ports (6846/6847 by default).
- Mounts `M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR` and `M8FLOW_TEMPLATES_STORAGE_DIR` (or defaults) so you can point the backend at local dirs instead of MinIO in the main stack.

Run with: `docker compose -f docker/minio.local-dev.docker-compose.yml up -d`.

---

## Production override (m8flow-docker-compose.prod.yml)

Use with: `docker compose --env-file .env -f docker/m8flow-docker-compose.yml -f docker/m8flow-docker-compose.prod.yml up -d`.

- **keycloak:** `command: ["start", "--import-realm"]` (production mode).
- **m8flow-backend:** `build.target: prod`, `platform: linux/amd64`.
- **m8flow-designer:** `platform: linux/amd64`.
- **m8flow-node-wire-proxy:** `platform: linux/amd64`; ARM hosts build it with Docker's amd64 emulation.

Set production values in `.env` (for example `KEYCLOAK_HOSTNAME`, `M8FLOW_BACKEND_DATABASE_URI`, secrets) before running.

**Docker Compose caveat:** The `m8flow-backend` service sets `KEYCLOAK_URL` and `M8FLOW_KEYCLOAK_URL` to `http://keycloak-proxy:6842` so server-side calls use the proxy, while browsers use the public URL (often `http://localhost:6842` or `http://<host>:6842`). For all other env semantics, see [Configuration](../docs/reference/configuration.md).

---

## Non-root and ports

- **Backend:** Runs as user `app` (UID 1000). Entrypoint runs as root only to chown the two volume mount dirs, then execs the app via gosu.
- **Designer:** Listens on **8080** inside the container; host port (default **6853**) is mapped to 8080.
- **Keycloak:** Base image runs as user `keycloak`; we keep that.

---

## Quick commands

From the repository root.

> `--env-file .env` is required. Compose resolves `${...}` interpolation against the
> *project directory*, which defaults to the compose file's own directory (`docker/`),
> not the repo root — so without the flag the root `.env` is never read and required
> variables such as `M8FLOW_CONNECTOR_PROXY_API_KEY` fail with "missing a value".
> (`env_file:` entries inside the file are a separate mechanism and do not feed
> interpolation.) Alternatively `export COMPOSE_FILE=docker/m8flow-docker-compose.yml`
> once, after which a bare `docker compose up -d --build` from the repo root works.
> Keycloak also needs the configured spoke-client secret at startup. Its entrypoint
> now fails with a clear message if that secret is missing and synchronizes the
> existing realm client to the configured value, so retained Keycloak volumes do
> not preserve stale credentials after container recreation.

```bash
# Full stack (dev backend, no init)
docker compose --env-file .env -f docker/m8flow-docker-compose.yml up -d --build

# Full stack + first-time init (MinIO buckets, process-models and templates sync)
docker compose --env-file .env --profile init -f docker/m8flow-docker-compose.yml up -d --build

# Production
docker compose --env-file .env -f docker/m8flow-docker-compose.yml -f docker/m8flow-docker-compose.prod.yml up -d --build

# Stop and remove volumes
docker compose --env-file .env -f docker/m8flow-docker-compose.yml down -v
```

Keycloak is healthy only after its login flows and realm bootstrap have completed.
The proxy waits for that readiness, so new installations cannot expose an
identity-first login page while organization seeding is still running. Username
and password are collected together in both the shared and master realms.

The healthcheck allows a 300-second startup grace period, followed by 12 failed
checks at 10-second intervals before reporting unhealthy (probe duration can
extend that window). Critical login-flow failures stop Keycloak immediately
after its bounded retries. Cold startup time depends on CPU and database
performance; inspect the entrypoint logs before extending these Compose settings.

The backend healthcheck probes the configured version's `/healthy` endpoint.
Exit code `0` means healthy; any non-zero exit code means unhealthy to Docker or
other container orchestrators. Configuration errors (such as an unsupported
`M8FLOW_API_VERSION` or invalid backend port) also return non-zero and print a
specific diagnostic to stderr; the code does not assign separate operational
meanings to different failure categories.

Normal rebuilds reuse the backend's Python dependency layer and Keycloak's Maven
cache. Avoid `--no-cache` for routine source changes. For theme-only edits, rebuild
just the authentication service with
`docker compose --env-file .env -f docker/m8flow-docker-compose.yml up -d --build keycloak keycloak-proxy`.

Access the app at **http://localhost:6853** (or the host/port you set via `M8FLOW_FRONTEND_PORT`). Keycloak admin and auth: **http://localhost:6842**.

---

## NATS Infrastructure (Optional)

If you require event-driven features, you can start the NATS infrastructure (server and monitoring endpoints) using the dedicated compose file.

### Prerequisites

The NATS stack expects the `m8flow_default` network (created when you start the main stack).

1. **Ensure the network exists**:
   The `m8flow_default` network is automatically created when you start the main `m8flow-docker-compose.yml` stack.

### Running NATS

1. **Start NATS**:

   ```bash
   docker compose -f docker/m8flow-nats-docker-compose.yml up -d
   ```

2. **Configure M8Flow**:
   Set `M8FLOW_NATS_ENABLED=true` in your `.env` file to enable NATS features in the backend.

3. **Start the NATS Consumer**:
   The `m8flow-nats-consumer` service is included in the main stack under the `nats` profile. Start it with:
   ```bash
   docker compose --env-file .env --profile nats -f docker/m8flow-docker-compose.yml up -d
   ```

   `m8flow-notification-worker` is not behind the `nats` profile. It always runs, because its
   periodic sweep emails external-form links whether or not NATS is enabled; with NATS on it
   also picks up the fast-path events.

NATS Client: `nats://${M8FLOW_NATS_USER:-admin}:${M8FLOW_NATS_PASSWORD:-admin}@localhost:${M8FLOW_NATS_PORT:-6845}`
NATS Monitoring: `http://localhost:${M8FLOW_NATS_MONITORING_PORT:-6851}`

The third-party NUI dashboard has been removed. Set `M8FLOW_NATS_MONITORING_ENABLED=true` to
enable the built-in **System → NATS** page in m8flow-designer. When the variable is unset it
follows `M8FLOW_NATS_ENABLED`, but `sample.env` sets it to `false`. The page is super-admin
only and read-only. Set `M8FLOW_NATS_MESSAGE_INSPECTION_ENABLED=true` to additionally allow raw
message payloads to be read; it is off by default because payloads carry tenant business
data and the streams retain them indefinitely.

**NATS Credentials**:
The default username/password is `admin:admin`. You can customize these in your `.env` file via `M8FLOW_NATS_USER` and `M8FLOW_NATS_PASSWORD`.
