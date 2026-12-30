# Upgrade m8flow

Move a Docker Compose deployment of m8flow to a newer release while keeping
its data. The backend migrates the database when it starts, so most upgrades
are a backup, a checkout, and a rebuild.

## Before you start

Before you upgrade, follow these steps:

1. Pick the release to upgrade to from the
   [releases page](https://github.com/AOT-Technologies/m8flow/releases).
2. Read every changelog section between your version and that release in
   [CHANGELOG.md](../../CHANGELOG.md). Do every step listed under
   **Breaking**. Within a major version there are none; see the
   [versioning policy](../reference/versioning.md).
3. Plan a maintenance window. Users can't sign in while Keycloak and the
   backend restart.

## Back up the databases

m8flow keeps its state in two PostgreSQL databases: m8flow's own and
Keycloak's. Back up both.

To back up both databases, run the following commands from the repository
root:

```bash
docker compose --env-file .env -f docker/m8flow-docker-compose.yml \
    exec -T m8flow-db pg_dump -U <postgres-user> <postgres-db> > m8flow-backup.sql
docker compose --env-file .env -f docker/m8flow-docker-compose.yml \
    exec -T keycloak-db pg_dump -U <keycloak-db-user> <keycloak-db-name> > keycloak-backup.sql
```

Replace the following:

- `<postgres-user>` and `<postgres-db>`: the `POSTGRES_USER` and `POSTGRES_DB`
  values in your `.env`.
- `<keycloak-db-user>` and `<keycloak-db-name>`: the `KEYCLOAK_DB_USER` and
  `KEYCLOAK_DB_NAME` values in your `.env`.

Also back up `data/process_models`, which holds the process model files.

## Upgrade

To upgrade, follow these steps:

1. Fetch the release and check out its tag:

   ```bash
   git fetch --tags
   git checkout <version>
   ```

   Replace `<version>` with the release, for example `2.1.0`.

2. Compare your `.env` with the new `sample.env`, and add any new settings the
   changelog says you need:

   ```bash
   diff <(grep -oE '^[A-Z_]+=' sample.env | sort) <(grep -oE '^[A-Z_]+=' .env | sort)
   ```

   Lines that start with `<` are settings in `sample.env` that your `.env`
   doesn't set. [Configuration](../reference/configuration.md) explains each one.

3. Rebuild and restart the stack:

   ```bash
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml up -d --build
   ```

   The backend applies database migrations at startup. If you set
   `M8FLOW_BACKEND_UPGRADE_DB=false`, run them yourself with
   `./m8flow-backend/bin/run_m8flow_alembic.sh` first.

4. If the changelog says the Keycloak realm changed, re-import it as the
   changelog describes.

## Upgrade from core `1.1.0b6` to `1.1.0b9`

Stop the backend, Celery worker, and Celery beat before taking the backup. Apply
the host migrations before starting the beta 9 services. Existing queued Signal
Starts retain their captured releases, including releases that were paused,
unpublished, or deleted after the signal was queued.

To roll back after beta 9 has processed signals, restore the pre-upgrade backup
before restarting beta 6. Beta 6 rejects the signal registry version that
beta 9 writes. Restoring the backup also rolls back writes made since the backup.

## Message and compensation migration names

The core migration revisions are now `message_correlation` and
`compensation_journal`. Historical stamps with a numeric namespace and a recognized schema purpose
remain supported by updated migration tooling after schema validation.
Use the neutral names for explicit migration targets.

Deploy the coordinated host and core migration updates before using these
names with standalone core Alembic tooling; older scripts cannot resolve
neutral stamps. The host normalizes its dedicated
`m8flow_core_alembic_version` message marker back to the host handoff baseline
`k2l3m4n5o6p7`, even when its own migrations are already at head. The host owns
all subsequent schema changes through forward migrations; standalone core
Alembic uses its separate neutral revision names. Existing host revisions remain
unchanged, and generic `alembic_version` rows are left untouched.

When an older host stamp requires replaying the immutable compensation-journal
revision over already upgraded tables, the migration environment first validates
the tables and temporarily restores that revision's original foreign-key shape.
The forward runtime migration restores tenant-qualified references in the same
transaction. On PostgreSQL and SQLite, a failed upgrade rolls back the schema
and stamps together; existing journal records and message receipts are retained.

Existing ticket-based host migration stamps and the old message ownership
table name are translated automatically without replaying table creation.
Existing provenance constraints and their ownership records are retained;
newly created constraints use neutral names. No manual stamping, table
recreation, or data migration is needed.

## Process model versions

The process-model version migration imports the model folders available under
`M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR`. Keep the catalog mounted during the
upgrade. Published and paused models receive V1, and existing drafts receive
V1 Draft. The original files remain available for recovery.

After the upgrade, PostgreSQL holds working copies and release history. Back
up PostgreSQL along with the model folder, which still holds process groups.
For a rollback to an older application release, use the pre-upgrade backup.
The older application reads its model files from that backup and cannot open
drafts or versions created in the upgraded database.

If a core upgrade includes a timer-start discovery fix, the backend automatically
runs the tenant-scoped [timer-start reconciliation](reconcile-timer-starts-after-core-upgrade.md)
after migrations during startup. It is safe to repeat and preserves active
schedules and their next-fire times. The documented command can be used to
inspect or manually retry a tenant if startup logs report a failed model.

## Upgrade to m8flow-core 1.1.0b20

Stop the backend and workers and back up PostgreSQL before upgrading. Run the
host migrations through `process_instance_business_key` with the new backend
installed before restarting the services. This adds the
[business key](../reference/http-api.md#business-keys) column to process
instances. Existing instances have no key.

If you use [triggers](trigger-processes-with-api-keys.md), upgrade
`m8flow-nats-consumer` too, after the migrations and before or together with the
backend. The new consumer can't start any process until the migration has run,
and an older consumer rejects triggers that carry a business key.

To roll back to beta 19, let every instance with a key finish first if you still
need to tell them apart. Then downgrade the schema to
`process_instance_cancellation` with the new backend still installed. This
removes the stored keys.

## Upgrade to m8flow-core 1.1.0b19

Beta 19 adds no database migration. Stop the backend and workers, upgrade, and
start them again.

Business Rule Tasks can now call any decision in any DMN file of their process
model. Models that call only the first decision of one DMN file, or have no DMN
file, run exactly as before.

Publishing now checks every decision a model calls. It fails when a decision is
defined in no DMN file of the model, in two files, or twice in one file. Releases
published before the upgrade keep starting; fix such a model before you
publish it again.

Before beta 19, a parent process and the process its call activity reaches
could call each other's decisions. Releases published before the upgrade keep
doing that, and still start and resume. When you publish such a model again,
add the decisions it calls to its own DMN files, or publishing fails.

For rollback to beta 18, first find the models that use several DMN files or
call a decision other than the first one in a file. Beta 18 can't start them:
they fail with `No DMN Diagram available`. There is no schema to downgrade.

## Upgrade to m8flow-core 1.1.0b18

Stop the backend and workers and back up PostgreSQL before upgrading. Beta 17
and beta 18 add no database migration of their own.

Before you upgrade, check your models for error end events that nothing
catches. They now put the process instance into the error state, where they used
to end their path. If the instance should carry on, catch the error or use a
plain end event.

Published models that start on a timer and call a process in another model are
registered during startup, and their timers begin to run. Before you upgrade,
publish the processes they call, and pause the models you don't want to run. A
timer that can't start its process holds up the other timers in its tenant.

After the upgrade, search the backend log for `Can't import process model`. Each
line names a published model that the engine rejected, with the reason. Signals
don't start that model until you fix it and publish it again.

Submitted form values no longer overwrite newer process data each time a task is
completed. A process instance that is already running applies its stored values
one last time on each branch.

For rollback to beta 16, first pause the models that start on a timer and call
a process in another model, because beta 16 can't start them. There is no
schema to downgrade.

## Upgrade to m8flow-core 1.1.0b16

Stop the backend and workers and back up PostgreSQL before upgrading. Run the
host migrations through `process_instance_cancellation` with the beta 16 backend
installed before restarting the services. This adds the table that stores who
cancelled a process instance and why. Existing tenants get the `process.cancel`
permission at their next permission sync.

Users named in a model's `lane_owners` no longer join the lane's group. They
keep the tasks they are named for, but stop receiving later tasks in that lane.
Existing group memberships stay as they are, so remove any you don't want, and
add users to the group yourself if you relied on this.

For rollback to beta 14, first let every `cancelling` instance finish, because
beta 14 doesn't know the `cancelling` and `cancelled` statuses. Then downgrade
the schema to `task_search_variables` with the beta 16 backend still installed.
This removes the stored cancel reasons.

## Upgrade to m8flow-core 1.1.0b14

Stop the backend and workers and back up PostgreSQL before upgrading. Run the
host migrations through `task_search_variables` with the beta 14 backend
installed before restarting the services. This adds the tenant-scoped task
search configuration and variable projection tables. Core reads the
configuration whenever it saves workflow state, so starting a workflow fails
until the migration has run. To enable variable search for a tenant, follow
[Search M8Flow tasks from Formsflow](search-tasks-from-formsflow.md#enable-variable-search-for-a-tenant).

Models with a conditional start event that were published before this upgrade
don't watch their conditions until you pause and resume them, or publish a new
version. If the process also contains a Call Activity, don't pause it: remove
the Call Activity or the conditional start and publish that version first. If
the model is already paused, it can't be resumed: make the same change,
unpublish it, then publish it.

For rollback to beta 12, downgrade the schema to `catalog_managed_signal_starts`
with the beta 14 backend still installed. This removes the task-search tables
created by the migration, including configuration and projected values. Back up
that data before downgrading.

## Upgrade to m8flow-core 1.1.0b12

Stop the backend and workers and back up PostgreSQL before upgrading. Run the
host migrations through `catalog_managed_signal_starts` with the beta 12 backend
installed before restarting the services. The migrations add the task claim
timestamp, assignment event details, and tenant-scoped task retry journal.
The final migration reconciles existing Signal Start subscriptions with the
published releases in the catalog while preserving captured deliveries.

For a rollback to beta 9, restore the pre-upgrade database backup. Downgrading
the schema to `host_signal_start_backfill` drops the assignment columns and
any retry journal created by the host upgrade, losing the corresponding data.

## Upgrade to m8flow-core 1.1.0b9

Stop the backend, Celery worker, and Celery beat before backing up the database.
Run the host migrations through `host_signal_start_backfill` with the beta 9
backend installed before starting the backend and workers. This adds the
conditional-start, fact, and signal-progress tables required by the engine.
The final migration registers Signal Starts for existing published releases.
For a rollback to an earlier release other than the beta 7 Data Store branch
described below, restore the pre-upgrade backup before starting the earlier
services. Restoring the backup also rolls back writes made after the backup.

To roll a database upgraded from the beta 7 Data Store branch back to that branch,
stop the backend and workers and back up the database. From `m8flow-backend`,
with the beta 9 checkout and its locked environment still available, run:

```bash
uv run --locked alembic -c migrations/alembic.ini downgrade \
  core_conditional_start_schema@merge_message_runtime_schema
```

Verify that the only active revision is `persistent_data_stores`, then start
the beta 7 backend and workers. The rollback preserves Data Store documents.
It removes conditional-start, fact, and signal-progress data in tables created
by this upgrade and retires queued work specific to those core features.

## Upgrade from 1.0.x to 2.0

The 2.0 upgrade runs a destructive migration, `c4d5e6f7a8b9`, that moves the
database to the schema contract introduced in `m8flow-bpmn-core` 0.2.1. `m8flow-core`
1.0.0, the renamed package this release ships with, uses the same schema. Read this section
before you start, and follow these steps in place of step 3 in
[Upgrade](#upgrade).

The migration does the following:

- It checks the data before it changes anything. It aborts if it finds data it
  can't convert safely: ambiguous or colliding process digests, task
  assignments that have no work item, human tasks that don't map to exactly
  one work item, permission targets that don't map to a resource, or events
  that can't get a category or timestamp. Fix the reported rows, restore the
  backup if needed, and run it again.
- It loses data. It copies `human_task` assignments to `work_item_user`, then
  drops `human_task`, `human_task_user`, and the old digest, serializer,
  tenant-identity, URI-target, and epoch timestamp columns.
- A downgrade restores the old tables and columns but not the values that
  were removed. To roll back with your data, restore the backup.

To upgrade from 1.0.x to 2.0, follow these steps:

1. Take and check the backups described in
   [Back up the databases](#back-up-the-databases).
2. Stop every process that writes to the database: the backend, the Celery
   worker and Flower, the NATS consumer, and the notification worker.

   ```bash
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml stop \
       m8flow-backend m8flow-celery-worker m8flow-celery-flower \
       m8flow-nats-consumer m8flow-notification-worker
   ```

   Don't run 1.0.x and 2.0 processes against the database at the same time.
   1.0.x can't run against the migrated schema.
3. Build the new images, then start only the backend so that it runs the
   migrations while nothing else writes:

   ```bash
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml build
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml up -d m8flow-backend
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml logs -f m8flow-backend
   ```

   Wait until the logs show that the migrations have finished and the backend
   is serving requests.
4. Start the rest of the stack:

   ```bash
   docker compose --env-file .env -f docker/m8flow-docker-compose.yml up -d
   ```

If the migration fails on PostgreSQL, the whole migration rolls back, so you
can fix the reported data and start the backend again.

MySQL and MariaDB commit schema changes as they go, so a failed migration can
leave the schema half changed. Don't retry the migration. Restore the backup,
fix the reported data, and start again from step 2.

## Check the upgrade

To check that the upgrade worked, follow these steps:

1. Check that the backend is healthy:

   ```bash
   curl http://localhost:6840/v1.0/status
   ```

2. Sign in to the designer as a non-admin user, such as an `editor`, and open
   **Home** and the task inbox.
3. Sign in as a tenant admin and open the tenant's members.
4. Start an instance of a published process model and complete its first task.

## Roll back

If the upgrade fails, stop the stack, check out your previous version, restore
both databases from the backups, and start the stack again. A migration can
change the schema, so don't start an older version against an upgraded
database.

## Related pages

- [Versioning and deprecation policy](../reference/versioning.md)
- [Troubleshoot m8flow](troubleshoot.md)
- [Configuration](../reference/configuration.md)
