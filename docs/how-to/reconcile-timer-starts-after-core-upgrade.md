# Restore timer-start schedules after a core upgrade

Some versions of `m8flow-core` change how BPMN timer start events are discovered. A process model can remain published while its existing database has no timer job for a timer start. After upgrading core, run the host's reconciliation command once for each affected tenant.

The command inspects published models in the selected tenant and selects only models whose primary BPMN has a timer start. It does not publish models or change their catalog status. Reconciliation runs under the tenant lock and is safe to repeat: if the current BPMN definition already has an active timer job, the existing job is retained, including its next-fire time. A missing or stale schedule is created from the model's current primary BPMN. Models in other tenants are never scanned.

Run a dry run first, then apply with the ID of a tenant user authorized to create process definitions in that tenant:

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

Run the command after the backend has been upgraded and its database migrations have completed. If a model fails, the command reports that model and continues with the others; fix the reported BPMN or authorization issue and rerun the same tenant-scoped command. Successful models are committed individually.
