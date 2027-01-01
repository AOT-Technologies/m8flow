# Changelog

All notable changes to m8flow are recorded in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and m8flow follows
[Semantic Versioning](https://semver.org/); see the
[versioning policy](docs/reference/versioning.md). Each release lists its
changes under **Added**, **Changed**, **Deprecated**, **Removed**, **Fixed**,
**Security**, and **Breaking**; a **Breaking** entry says what to do before or
after you upgrade.

## [Unreleased]

### Breaking

* Saving, importing or publishing a BPMN file that contains Conversation or Choreography elements now fails with `unsupported_bpmn` and a message naming the construct. These modeling-only elements used to be accepted and then ignored. Versions that are already published keep starting instances, but you must remove these elements before you save, publish or resume the model again. See [BPMN support](docs/reference/bpmn-support.md#rejected-constructs).

* Publishing or resuming a process that has both a conditional start event and a Call Activity now fails with `unsupported_bpmn`. Versions that are already published can still be started by hand, but remove the Call Activity or the conditional start and publish that change before you pause the model. See [the beta 14 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b14).

* An error end event that nothing catches now puts the process instance into the error state. It used to end its path like a plain end event, and the instance could still complete. Check your models before you upgrade; see [the beta 18 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b18).

* Connector error messages no longer contain the remote service's response body. If a model reads the body out of an error message, change it to use the error's `code`. People who may see task data find the start of the body in the failed task's details.

### Added

* Business keys: start a process with your own ID for the work, such as an order number, in the `X-M8FLOW-Business-Key` header or as `businessKey` in the body. The start endpoints and the event trigger accept it. While an instance with that key is unfinished, a second start of the same process model returns HTTP 409 `duplicate_business_key` with the existing instance's ID and status, and starts nothing. The key is shown and searchable in the instance list, shown on the instance detail page, returned and filterable in the Task Review search and count, and readable in processes as `business_key`. The key can't be changed after the start. The migration adds a column to process instances, and a database trigger that refuses a changed key. Try it with the [sample models](docs/examples/business-key/README.md). Run the migration first, then upgrade `m8flow-nats-consumer` before or together with the backend: the new consumer needs the column, and an older one rejects triggers that carry a key. See [Business keys](docs/reference/http-api.md#business-keys) and [the upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b20).

* Process instance cancel: `POST /v1.0/m8flow/process-instances/<instance-id>/cancel` runs the compensation handlers of the instance's completed work, newest first, then ends it with the new `cancelled` status (`cancelling` while a handler waits). An optional reason is stored and shown on the instance's events. The new `process.cancel` permission goes to `tenant-admin` and `editor`, like terminate; the migration adds the `m8flow_process_instance_cancellation` table, and existing tenants get the grant at their next permission sync. `has_failed_cancel` on the instance detail and list, also a list filter, reports a cancel that is incomplete because a handler failed.

* Formsflow can search and count Task Review work through the V2 API. `POST /v2.0/m8flow/task-review/search` filters by process, task, lane group, title, assignee, state and dates, plus declared process and task variables, and returns variable columns. Each row also identifies its process model, task GUID, assignee name and lane group. `POST /v2.0/m8flow/task-review/count` counts up to 50 filters in one request without returning tasks. Both stay within the caller's candidate scope. Core beta 14 supports variable criteria for tenants listed in `M8FLOW_TASK_VARIABLE_SEARCH_TENANTS` after migration and backfill; see [Search M8Flow tasks from Formsflow](docs/how-to/search-tasks-from-formsflow.md).

* Processes can handle errors from service and script tasks. A connector proxy that doesn't answer in time raises `ConnectorTimeout`, which an error event can catch. Error event sub-processes can be added in Designer, and they also catch errors from scripts and connectors. The properties panel has the error's name, code and variable. See [Handle errors in a process](docs/how-to/handle-errors.md) and its [sample models](docs/examples/error-handling/README.md).

* Clicking a failed task on the process instance diagram, or the event that caught its error, shows the error code, message, failed task and time. The response body is included only for users who may see task data, with the secret values m8flow knows removed.

### Changed

* **Check processes that receive numbers or booleans as text.** Values from forms, external form pages and events now keep the type and length they were sent with. Text such as `"1500"` or `"false"` used to become a number or a boolean; it now stays text. A condition like `amount > 1000` then fails, `level == 2` no longer matches, and `approved` is true for the text `"false"`. Send real numbers and booleans, or convert them in a script. Values that are not valid JSON numbers, such as `NaN`, are refused.

* Start `variables` are no longer limited to 253 characters each.

* The designer posts only the fields of the task's form, not every process value. It leaves out a read-only value the process already has, unless the field is required. Read-only checkboxes and sections can no longer be edited.

* An instance in `error` can now be terminated, including one whose cancel is incomplete because an undo step failed. Terminating it gives up any undo steps that are left and frees its business key. Before, the request returned HTTP 409.

* Source files carry an SPDX copyright and license header (`Apache-2.0`, AOT Technologies Inc.), and the compliance workflow fails when one is missing. `bin/compliance/add-license-headers.sh --all` adds any missing headers.

* The Processes, Templates, Process Instances and Task Review pages keep their title, actions, search and filters in place while the list scrolls. Table column headings stay pinned, pagination and the record count stay at the bottom, and a **Back to top** button appears once you scroll down. Processes, Process Instances and Task Review offer 25, 50 or 100 rows per page; Processes is now paginated, and Task Review shows 25 rows by default instead of 20.

* Fresh Keycloak realm imports now include a `reviewer` group and a sample reviewer account assigned to it. Existing realms and shared-realm organization memberships are not migrated automatically; see [Identity provider prerequisites](docs/auth-provider/prerequisites.md#realms) before provisioning or upgrading realm-per-tenant deployments. The bundled realm accounts are for development/demo use and must not retain their sample credentials in exposed environments.

### Added

* Since `m8flow-core` 1.1.0b19, a process model can use several DMN files, and several decisions in one DMN file; there is no setting to turn it on. See [the beta 19 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b19). Models that call only the first decision of one DMN file, or have no DMN file, run exactly as before. Publishing fails with a clear message when a Business Rule Task calls a decision that no DMN file of the model defines, or that two files define. The Designer's **Select Decision Table** lists every decision as `file.dmn · decision name`.

### Fixed

* Upgrading a 2.1.1 or earlier database no longer crashes the backend on startup with `relation "task_search_configuration" does not exist`. It happened when a tenant had an unfinished process instance from before the signal registry and a published model that uses signals. The migration that registers signal starts now does its work after all the other migrations. Upgrade such a database straight to `head`: stopping at a revision in between is refused with a clear message.

* Upgrading a 2.1.1 or earlier database on PostgreSQL no longer hangs or fails with `deadlock detected` when the scheduler polls or a process starts during the migrations. The migrations now wait for that work to finish before they lock any table.

* The backend uses `m8flow-core` 1.1.0b20. An instance that is terminated or cancelled while a start or a retry is still running it now stays ended; before, saving that run brought it back. A Business Rule Task whose `calledDecisionId` has spaces or line breaks around it now finds its decision. See [the beta 20 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b20).

* Since `m8flow-core` 1.1.0b18, a process that starts on a timer can call a process in another model. A published model that did this and also used a signal stopped the backend from starting after an upgrade, with `no call_activity_resolver was supplied`. See [the beta 18 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b18).

* One published model that the engine can't import no longer stops the backend from starting after an upgrade. The upgrade logs `Can't import process model` with the model, the tenant and the reason, and carries on. Signals don't start that model until you fix it and publish it again.

* A process that starts on a timer now runs when it calls a process in another model. Before, every scheduler poll failed on it and held up the other timers in its tenant.

* Completing a task no longer writes every earlier form value back into the process, which undid changes made by scripts and call activity mappings in between.

* Since `m8flow-core` 1.1.0b16, files with one executable pool next to other pools publish and start as a single process again, and users named in `lane_owners` no longer join the lane's group. Run the host migration before restarting the services; see [the beta 16 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b16).

* Since `m8flow-core` 1.1.0b14, a process that begins with a signal can contain Call Activities, and invalid timer-start `timeCycle` values are rejected on publish. Run the host migration before restarting the services; see [the beta 14 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b14).

* A script's change to a submitted value is no longer undone when a later form is completed. Instances that are already running apply their old values one last time.

* The host scheduler now drains durable BPMN signal deliveries, so one throw reaches eligible catches and boundaries across process instances and starts matching Signal Start processes within its tenant. Signal Starts follow the published model lifecycle, including releases with multiple BPMN files.

* With `m8flow-core` `1.1.0b9`, collaboration models accept validated BPMN correlation keys, properties, subscriptions and bindings. Internal messages select the matching receiver within the shared collaboration group. External delivery accepts `collaborationCorrelationKey`, and Designer preserves qualified correlation references on XML import and export. See [the beta 9 upgrade instructions](docs/how-to/upgrade.md#upgrade-to-m8flow-core-110b9).

* Saving or creating a model from a template now supports inline compensation handlers in regular embedded subprocesses. The backend uses `m8flow-core` 1.1.0b9 to validate these models and run their undo handlers after the containing subprocess completes. The host migration adds the core start-state tables for existing databases.

* Signal intermediate catches after exclusive event-based gateways can be saved
  and published. With the corresponding core race fixes, signal/timer and modeled
  collaboration-message races execute only the winning branch with
  `m8flow-core` 1.1.0b9.
  The first event consumed by the runtime wins: a signal published after a timer
  deadline can win while timer processing is delayed. Each gateway supports at
  most one timer catch branch; additional branches are rejected on save/publish.

* Task Review lists every pending task for regular users. It used to stop at the newest 50, so `total` never went above 50 and later pages were empty.

* Collaboration participants can start after workflow locking expires the authenticated user. PostgreSQL RLS transaction hooks now use resolved request authorization without loading ORM state while a transaction or savepoint is opening.

* External form pages hosted on another site, such as formsflow, can load and submit their task again. The public external form endpoints (`/v{version}/m8flow/external-forms/{reference_id}` and its `/submit`) now answer browser CORS checks from any origin, including Chrome's private network check when the backend is on a local or intranet address, so the form's origin no longer has to be listed in `M8FLOW_BACKEND_CORS_ALLOW_ORIGINS`.

* A script that fails in a background run, such as after a timer, now leaves a readable message on the process instance and its failed task.

* An error goes to the nearest event that catches it. An error boundary event further out used to win over a closer error event sub-process.

### Security

* The public external form endpoints accept requests from any origin but never with credentials; the reference ID in the link is their only authorization. Every other route, including the signed-in `/m8flow/external-forms/{work_item_id}/submit`, keeps the allowlisted, credentialed CORS policy.

## [2.0.0] - 2026-11-11

### Added

* BPMN collaboration start options in the backend and Designer. With a collaboration-capable `m8flow-core` wheel, users can select an executable pool and supply a correlation key. The host migration adds the correlation column and index.

* Open-source project policies: a [security policy](SECURITY.md) with private vulnerability reporting, a [contributing guide](CONTRIBUTING.md), a [code of conduct](CODE_OF_CONDUCT.md), [governance](GOVERNANCE.md), and [support](SUPPORT.md) pages, and issue templates.
* The repository is [REUSE](https://reuse.software/) compliant, and [DEPENDENCIES.md](DEPENDENCIES.md) lists the license of every runtime dependency. CI checks file licensing, dependency licenses and vulnerabilities, high-severity Bandit findings, secrets across the git history, and CodeQL, and runs the tests across the supported Python and Node.js versions.
* Images are built once, from a merge to `main` (`sha-<commit>`), and release candidates (`X.Y.Z-rc`) and final releases (`X.Y.Z`) only add tags to them. Final releases are approved on the `release` environment, and their GitHub Release carries CycloneDX SBOMs, SHA-256 checksums, a Sigstore signature, and build-provenance attestations. See [Release and roll back m8flow](docs/how-to/release-and-roll-back.md) and the [versioning policy](docs/reference/versioning.md).
* `m8flow-designer` is now built and served by Docker Compose as the primary UI, on port **6853**.
* Global tenant selector for super-admins that scopes process-instance and task lists by the selected tenant.
* Named, multi-key-per-tenant NATS API keys (Manage Token page). Each key has its own name, optional process scope, optional expiry (30/90/365 days or never), and can be revoked independently, so an integration can rotate or revoke its key without affecting others. Key values are shown once at creation and never stored in plaintext.
* Built-in **NATS** monitoring page in m8flow-designer (**System → NATS**, `/system/nats`), replacing the removed third-party NUI embed. Super-admins see JetStream streams, per-consumer pending/acked figures with an Active/Lagging/Stalled state, and the most recent messages per stream, read live from the broker's own monitoring endpoints. NATS events are also recorded in a new event-audit table (outcome, failure reason, created process instance). Broker-wide endpoints are super-admin only, and tenant-admins read their own tenant's event history. All `/m8flow/nats/*` endpoints are read-only; raw payloads need `M8FLOW_NATS_MESSAGE_INSPECTION_ENABLED` (off by default) and are redacted before they are truncated.
* m8flow's own **Celery** page replaces Flower in m8flow-designer (**System → Celery**, `/system/celery`). Super-admins get Flower's views: a dashboard, workers (online and recently offline) with Flower's per-worker numbers (received, succeeded, failed, load average) and a total, each with pool, queues, live tasks, task counts, revoked tasks, per-worker limits, system usage, safe broker settings and masked configuration, task history with filters, search, sortable columns, paging and task details with child tasks, per-type outcomes and runtimes, and broker queues with consumers. Workers record task history from their own Celery signals into a new `m8flow_celery_task` table (migration `a8c1e2f3b4d5`), so it survives restarts with no extra service; arguments, results and tracebacks are redacted before they are stored. Flower's control actions (revoke or terminate, rate and time limits, pool grow, shrink, autoscale and restart, queue consumers, worker shutdown) are super-admin only, confirmed in the UI, logged with the actor, and can be turned off with `M8FLOW_BACKEND_CELERY_CONTROL_ENABLED=false`. The compose worker keeps revoked task ids in a state file on the new `celery_worker_state` volume (`M8FLOW_BACKEND_CELERY_WORKER_STATE_DB`), so a restart no longer runs tasks revoked from the page.
* The third-party NUI dashboard is no longer embedded in the **NATS** monitoring section. It could not be extended with the metrics we need (queued/pending counts, consumer lag, stream detail), had no m8flow authentication or tenant scoping, and could only be shown as an opaque cross-origin iframe.

### Changed

* The legacy `m8flow-frontend` service was removed from Docker Compose; `m8flow-designer` replaces it as the only UI container.
* Headings in the designer and the Keycloak login theme now use Poppins instead of Aron.
* `M8FLOW_BACKEND_URL_FOR_FRONTEND` now defaults to `http://localhost:6853`, so Keycloak's primary post-logout redirect targets the designer.
* Super-admin tenant filtering on the Template Library now also includes PUBLIC templates from other tenants (tenant-owned OR public), mirroring regular tenant scoping. Filtering by a tenant therefore returns that tenant's templates plus all public templates.
* NATS API key management (create/revoke) is now restricted to `tenant-admin` only; read access is `tenant-admin` and `super-admin`. (Previously `integrator` could also manage tokens.)
* The backend now depends on `m8flow-core` 1.0.0, the renamed `m8flow-bpmn-core`. Its database schema is the same as `m8flow-bpmn-core` 0.2.1, so the rename needs no migration of its own.
* The backend now installs `m8flow-core` from [PyPI](https://pypi.org/project/m8flow-core/) (pinned to `1.0.0b1`, the same engine code as the earlier 1.0.0 wheel) instead of a wheel committed under `m8flow-backend/vendor/`. The `stage_local_wheel.sh` and `update_local_wheel_metadata.py` scripts were removed.
* The backend now pins `m8flow-core` `1.0.0b3`. It adds BPMN call activities, schedules a timer start event inside an event subprocess as a timer of the running instance instead of starting extra instances, and needs SpiffWorkflow 3.2.0 or later. Its database schema is unchanged, so no migration is needed.

### Removed

* The legacy `m8flow-frontend/` tree, `docker/m8flow.frontend.Dockerfile`, and its entrypoint script. The `m8flow-frontend` image is no longer built.
* Browser telemetry (Faro), which only the legacy frontend sent: the Alloy Faro receiver, host port 6865, the `m8flow-frontend` Grafana dashboard, and the `M8FLOW_ALLOY_FARO_*` and `M8FLOW_FRONTEND_FARO_*` variables.
* The legacy Spiff-based `m8flow-connector-proxy` (Compose profile `legacy-connector-proxy`), its CI/CD and release jobs, and its Grafana dashboard. `m8flow-node-wire-proxy` is the only connector proxy.
* The Aron font, which had no confirmed license, and the unused Font Awesome Pro files from the Keycloak login theme, which were under a commercial license.
* Unused SpiffArena helper scripts in `bin/` (subtree sync, editor, and local-run scripts for removed trees).
* Unused `sample.env` variables: `FLASK_ENV`, `FLASK_APP`, `KEYCLOAK_HOSTNAME_URL`, `KEYCLOAK_ENABLE_CLIENT_AUTH`, `LEGACY_CONNECTOR_PROXY_PORT`, and `M8FLOW_STARTUP_DIAGNOSTICS`.

### Fixed

* SMTP and Slack service tasks can attach files by path again. `m8flow-node-wire-proxy` now mounts the `smtp_attachments` and `slack_attachments` volumes read-only and sets the matching attachment directories. Before, only the legacy connector proxy mounted them, so node-wire rejected every path attachment.
* The Celery worker and Flower reach Redis in Docker again: the Celery app now reads `M8FLOW_BACKEND_CELERY_BROKER_URL` (what compose and `sample.env` set) before its older fallback names, instead of defaulting to `redis://localhost:6379/0` inside the container.
* The core 0.2.0 upgrade migration (`b2c3d4e5f6a7`) no longer aborts on `json_data` rows that nothing references. Those payloads (left behind by deleted tasks and instances) have no tenant to be scoped to and nothing can read them, so they are dropped and counted in the migration log. A missing payload, an unknown tenant or a null reference still aborts before anything is changed.
* The NATS API key migration (`7d4b1e9c3a20`) drops the old `m8flow_nats_api_key` placeholder table only when it is empty. Nothing reads it (keys live in `m8flow_nats_api_keys`); a placeholder that holds rows is left untouched.
* The MCP server image builds again. It is now built from the repository root (`docker build -f m8flow-mcp/Dockerfile .`) and installs `m8flow-telemetry` first, since pip cannot resolve that `uv` path dependency.
* The designer image can show **System → Celery** again: the Flower URL is a `VITE_M8FLOW_CELERY_FLOWER_URL` build arg (compose passes `M8FLOW_CELERY_FLOWER_URL`).
* Looking up a user by Keycloak identity no longer fails with `'UserModel' object has no attribute 'updated_at_in_seconds'` (a 500 on `/v1.0/onboarding` when the user's row came from another Keycloak host).
* A user reached through two Keycloak hosts no longer gets a second local account. Browsers use the public Keycloak URL and member sync used the internal one, so the same person could end up with two rows, and a NATS trigger naming that username failed with "User not found". Users are now matched by realm and Keycloak user ID, member sync uses the public issuer, and the NATS consumer starts existing duplicates as the account logins use. Two different people sharing a username are now reported as ambiguous.

### Security

* The NATS API key routes (`/m8flow/nats-tokens`) now enforce their tenant-admin grants. Before, any signed-in member of a tenant, including editors and reviewers, could create, list and revoke that tenant's keys.
* Permission checks count only the groups of the active tenant. A user who is tenant-admin in one organization no longer carries tenant-admin rights into another organization where they hold a lesser role.

### Breaking

* Upgrading from 1.0.x runs the destructive migration `c4d5e6f7a8b9`, which moves the database to the schema contract introduced in `m8flow-bpmn-core` 0.2.1 and used unchanged by `m8flow-core` 1.0.0. It copies human-task assignments to work items and drops `human_task`, `human_task_user`, and the old digest, serializer, tenant-identity, URI-target, and epoch timestamp columns. A downgrade restores the old structure only, not the removed values. **Back up the databases, and stop the backend, the Celery worker and Flower, the NATS consumer, and the notification worker before you migrate.** The migration aborts before changing anything if it finds ambiguous process digests, orphaned task assignments, or other data it can't convert. On MySQL and MariaDB a failed migration isn't rolled back, so restore the backup instead of retrying. See [Upgrade from 1.0.x to 2.0](docs/how-to/upgrade.md#upgrade-from-10x-to-20).
* `GET /v1.0/m8flow/task-review` now returns **403 Forbidden** when the caller lacks the dedicated Task Review permission. Previously, unauthorized callers received a successful empty page, which was indistinguishable from having no assigned tasks. Authorized callers with no tasks still receive an empty page. Update API clients that treated the previous 200 response as an empty inbox.
* NATS triggers now require `M8FLOW_NATS_TOKEN_SALT` to be a private value of at least 32 characters, set identically on the backend and `m8flow-nats-consumer` (generate one with `openssl rand -hex 32`). The salt signs each trigger event so the broker never carries a usable API key. While it is unset, a placeholder published in this repo (such as `changeme_nats_salt` from `sample.env`), or shorter than 32 characters, `POST /v1.0/m8flow/events/m8flow-trigger` answers `503 nats_signing_not_configured`, the backend logs an error at boot, and `m8flow-nats-consumer` refuses to start. It also refuses to start when `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` is not a positive whole number. **Set the salt before upgrading any deployment with `M8FLOW_NATS_ENABLED=true`.** Changing the salt invalidates NATS API keys already issued, so re-issue them from the Manage Token page.
* Signed NATS trigger events are only accepted within `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` (default 300) of being issued, so a captured event cannot be replayed. Triggers that wait in the stream longer than that, such as through a consumer outage, are dropped instead of being processed late. They are recorded with the new outcome `rejected_stale` (shown as *Rejected: stale* on the NATS page and in the consumer's failures-by-outcome metric), so they can be alerted on apart from forged events; see the [consumer runbook](m8flow-nats-consumer/README.md#runbook-triggers-dropped-as-rejected_stale).
* `M8FLOW_FRONTEND_PORT` now defaults to **6853** (was 6841) and maps the `m8flow-designer` service. Existing `.env` files keep their old value and will serve the designer on 6841 until updated; bookmarks to `http://localhost:6841` stop working. Keycloak redirect URIs change with it, so the realm must be re-imported for sign-out to land on the new origin.
* The `nats-ui` service and its `nui-db` volume are removed from [docker/m8flow-nats-docker-compose.yml](docker/m8flow-nats-docker-compose.yml), freeing host port `6852`. The `M8FLOW_NATS_UI_URL` and `M8FLOW_NATS_UI_PORT` settings are replaced by `M8FLOW_NATS_MONITORING_ENABLED` (default `false`), which gates the backend NATS monitoring API. Deployments that set `M8FLOW_NATS_UI_URL` must switch to `M8FLOW_NATS_MONITORING_ENABLED=true` for the **NATS** page to load data, and can reclaim disk with `docker volume rm m8flow-nats-stack_nui-db`.
* The legacy single-token-per-tenant NATS model (`m8flow_nats_tokens`) is removed on upgrade and replaced by named API keys (`m8flow_nats_api_keys`). Because legacy tokens are stored only as one-way hashes and use an incompatible format, they cannot be migrated. **All existing NATS trigger integrations stop working after upgrade and must generate a new key** from the Manage Token page (tenant-admin). Coordinate this rollout with integration owners. The Alembic downgrade recreates the legacy table structure but does not restore any token values.
* The `m8flow-frontend` image is no longer built or published. Deployments that still pull it (for example from `m8flow-deployment`) keep running the last published tag; switch them to the `m8flow-designer` image.
* The `legacy-connector-proxy` Compose profile and the `m8flow-connector-proxy` image are removed. `docker compose --profile legacy-connector-proxy` now starts nothing extra. Point any service tasks still using it at `m8flow-node-wire-proxy`, which was already the default.
* Browser telemetry (Faro) is removed, along with Alloy host port `6865`. Existing `.env` files that still set the removed variables keep working; the values are ignored.
* The `m8flow-keycloak` image no longer has default admin passwords. Its entrypoint refuses to start, in every start mode, unless `KC_BOOTSTRAP_ADMIN_PASSWORD` (the bootstrap admin) and `KEYCLOAK_SUPER_ADMIN_PASSWORD` (the permanent `super-admin` user) are set; before, they fell back to `admin` and `super-admin`. `m8flow-backend/keycloak/start_keycloak.sh` likewise needs `KEYCLOAK_ADMIN_PASSWORD` and `KEYCLOAK_SUPER_ADMIN_PASSWORD`. Docker Compose already passes both. **Set both from secrets in every other deployment, such as the `m8flow-iam` Helm chart, before upgrading**, or Keycloak exits at start-up with an error naming the missing variable. Environments first started with the old defaults keep those passwords until you change them in Keycloak.

## [1.0.0] - 2026-03-31

### Added

* Initial release with features
    * Multi-tenant Workflow Engine
    * Workflow Template Library
    * Connectors
    * Event-based Workflow Execution

### Known issues

* In this release, only Docker deployment is supported.
* Local backend and frontend development are not available.

[Unreleased]: https://github.com/AOT-Technologies/m8flow/compare/2.0.0...HEAD
[2.0.0]: https://github.com/AOT-Technologies/m8flow/releases/tag/2.0.0
[1.0.0]: https://github.com/AOT-Technologies/m8flow/releases/tag/1.0.0
