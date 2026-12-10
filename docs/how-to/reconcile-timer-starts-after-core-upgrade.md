# Restore timer-start schedules after a core upgrade

Some versions of `m8flow-core` change how BPMN timer start events are discovered. A process model can remain published while its existing database has no timer job for a timer start. The backend now automatically reconciles published timer-start models across active tenants during each backend startup, after the migration step. This covers existing installations when they deploy the updated backend/core version.

The backfill inspects only published models whose primary BPMN has an executable timer start. It does not publish models or change catalog status. Reconciliation runs under the tenant lock and is safe to repeat: if the current BPMN definition already has an active timer job, the existing job is retained, including its next-fire time. A missing or stale schedule is created from the model's current primary BPMN. Each model is reconciled within its own tenant scope. If a tenant has no local user, or a model cannot be reconciled, the backend logs the failure and retries on a later startup; the backend continues starting.

To inspect or manually retry one tenant, run a dry run first, then apply with the ID of a tenant user authorized to create process definitions:

```sh
docker compose exec m8flow-backend \
  python /app/m8flow-backend/bin/reconcile_published_timer_starts.py \
  --tenant-id <tenant-id>

docker compose exec m8flow-backend \
  python /app/m8flow-backend/bin/reconcile_published_timer_starts.py \
  --tenant-id <tenant-id> \
  --user-id <authorized-user-id> \
  --apply
```

The automatic backfill uses an internal authorization policy scoped to importing the published BPMN for the exact tenant and model being reconciled. It does not change authorization for user initiated imports or API requests. The manual command continues to use normal process-definition import authorization. If a model fails, the command reports it and continues with other models; fix the reported issue and rerun the tenant-scoped command. Successful models are committed individually.
