# M8Flow NATS Consumer

Standalone Python service that bridges NATS JetStream to M8Flow's workflow engine (`m8flow-core` via `m8flow_backend.workflow`). It processes only trigger events the backend signed after authenticating the caller's API key, then instantiates workflow processes natively inside the Flask application context — no HTTP hop to the backend required.

---

## How it Works

1. **An external system calls** `POST /v1.0/m8flow/events/m8flow-trigger` with its API key in the `X-M8FLOW-NATS-API-Key` header. The backend authenticates the key and checks its process scope.
2. **The backend publishes** an event to `m8flow.events.<tenant-slug>.trigger`. It carries the key's public id (`api_key_id`) and an HMAC signature, never the raw key, because JetStream retains every message.
3. **The consumer** verifies the signature, refuses events whose signed `issued_at` is more than `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` (default 300) from now, re-checks that the key is still active and scoped for the process, and drops duplicate event ids (NATS KV, keyed `tenant_id-event_id`).
4. **The process starts as the key's owner** (the user who created the key) through `m8flow_backend.workflow.start`. The request's `data` becomes process variables, with the types you send. Instance metadata keeps a text copy, cut to 255 characters.

Publishing straight to NATS is not supported: the consumer rejects any event without a valid backend signature.

---

## Services

This directory holds two services. Both run from the `m8flow-backend` image in
[docker/m8flow-docker-compose.yml](../docker/m8flow-docker-compose.yml).

| Service | Script | Runs |
| ------- | ------ | ---- |
| `m8flow-nats-consumer` | `trigger_event_consumer.py` | Only with the `nats` profile, and idles unless `M8FLOW_NATS_ENABLED=true`. Starts processes from signed trigger events and publishes the broker metrics shown in the Grafana NATS dashboards. |
| `m8flow-notification-worker` | `notification_worker.py` | Always. Emails external-form links from the `M8FLOW_NOTIFICATIONS` stream, and runs a database sweep that catches missed events and prunes old NATS event-audit rows. Without NATS it runs only the sweep. |

---

## Environment Variables

All NATS environment-variable settings live in the NATS section of [sample.env](../sample.env).

### Trigger consumer

When enabled, the consumer refuses to start when a required variable is missing.

| Variable | Required | Example / default | Description |
| -------- | -------- | ----------------- | ----------- |
| `M8FLOW_NATS_ENABLED` | No | `false` | Master switch. The compose service idles unless it is `true`. |
| `M8FLOW_NATS_URL` | Yes | `nats://admin:admin@localhost:6845` | NATS server URL, with the `M8FLOW_NATS_USER` / `M8FLOW_NATS_PASSWORD` credentials. In Docker Compose it is set to `nats://<user>:<password>@nats:4222`. |
| `M8FLOW_NATS_STREAM_NAME` | Yes | `M8FLOW_EVENTS` | JetStream stream name |
| `M8FLOW_NATS_SUBJECT` | Yes | `m8flow.events.>` | Subject filter for subscription |
| `M8FLOW_NATS_DURABLE_NAME` | Yes | `m8flow-engine-consumer` | Durable consumer name |
| `M8FLOW_NATS_FETCH_BATCH` | Yes | `10` | Pull batch size per loop iteration |
| `M8FLOW_NATS_FETCH_TIMEOUT` | Yes | `2.0` | Fetch timeout in seconds |
| `M8FLOW_NATS_DEDUP_BUCKET` | Yes | `m8flow-dedup` | NATS KV bucket used for deduplication |
| `M8FLOW_NATS_DEDUP_TTL` | Yes | `86400` | Seconds to remember an event id to block duplicate processing |
| `M8FLOW_NATS_TOKEN_SALT` | Yes | output of `openssl rand -hex 32` | Server secret that peppers stored API-key hashes and signs trigger events. Must be the same for the backend and this consumer. While it is unset, a placeholder published in this repo, or shorter than 32 characters, the backend refuses to sign triggers and this consumer refuses to start. Changing it invalidates API keys already issued. |
| `M8FLOW_BACKEND_URL` | Yes | `http://localhost:6840` | The backend's public URL, as the backend itself uses it. Duplicate user rows that the backend signed under this issuer are skipped when resolving a trigger's initiator. Compose passes it from `.env`. |
| `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` | No | `300` | Oldest signed trigger accepted, in seconds. Must be a positive whole number or the consumer refuses to start. |
| `M8FLOW_NATS_BROKER_METRICS_INTERVAL_SECONDS` | No | `20` | How often the consumer polls the broker for stream and consumer metrics. Polling faster than about half of `OTEL_METRIC_EXPORT_INTERVAL` buys nothing. |
| `M8FLOW_NATS_MAX_RECONNECTS` | No | `-1` | Reconnect attempts before giving up. `-1` retries forever. |

### Notification worker

All optional. The worker also reads `M8FLOW_NATS_URL`, `M8FLOW_NATS_FETCH_BATCH`, `M8FLOW_NATS_FETCH_TIMEOUT` and `M8FLOW_NATS_MAX_RECONNECTS`.

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `M8FLOW_NATS_NOTIFICATIONS_STREAM_NAME` | `M8FLOW_NOTIFICATIONS` | Notification stream, kept apart so the trigger consumer never sees it |
| `M8FLOW_NATS_NOTIFICATIONS_SUBJECT` | `m8flow.notifications.>` | Subject filter for notification events |
| `M8FLOW_NATS_NOTIFICATIONS_DURABLE_NAME` | `m8flow-notification-worker` | Durable consumer name |
| `M8FLOW_NOTIFICATION_SWEEP_INTERVAL_SECONDS` | `60` | How often the sweep re-checks pending requests |
| `M8FLOW_NATS_AUDIT_RETENTION_DAYS` | `90` | How long finished NATS event-audit rows are kept before the sweep prunes them. `0` disables pruning. |

The worker needs SMTP to send emails. SMTP is not set through environment variables. Each tenant sets it in **Setup → Configuration variables**:

| Name | Required | Description |
| ---- | -------- | ----------- |
| `NATS_SMTP_HOST` | Yes | SMTP server host |
| `NATS_SMTP_FROM_EMAIL` | Yes | Sender address |
| `NATS_SMTP_PORT` | No | SMTP port. Defaults to `587`. |
| `NATS_SMTP_USERNAME`, `NATS_SMTP_PASSWORD` | No | SMTP login |
| `NATS_SMTP_STARTTLS`, `NATS_SMTP_SSL` | No | `true` to turn on STARTTLS or SSL |

These are separate from the `SMTP_*` values that the BPMN email connector reads. While a tenant is missing `NATS_SMTP_HOST` or `NATS_SMTP_FROM_EMAIL`, its emails are held as `smtp_unconfigured`. Once both are set, the sweep sends them.

### NATS monitoring page

These are backend settings. They control the read-only **System → NATS** page in m8flow-designer, which is super-admin only.

| Variable | Default | Description |
| -------- | ------- | ----------- |
| `M8FLOW_NATS_MONITORING_ENABLED` | Follows `M8FLOW_NATS_ENABLED` (`sample.env` sets `false`) | Turns on the **System → NATS** monitoring page. |
| `M8FLOW_NATS_MESSAGE_INSPECTION_ENABLED` | `false` | Lets super-admins view NATS message content on the **NATS** page. Payloads carry tenant business data and the streams keep them indefinitely, so leave it off unless needed. |

---

## Docker Compose

To run the NATS event stack locally with Docker Compose:

1. In `.env`, set `M8FLOW_NATS_ENABLED=true`, `M8FLOW_NATS_MONITORING_ENABLED=true` and a private `M8FLOW_NATS_TOKEN_SALT`.

2. Start the main m8flow stack with the `nats` profile so the consumer is included. This also creates the `m8flow_default` network that the NATS server joins:

```bash
docker compose --env-file .env --profile nats -f docker/m8flow-docker-compose.yml up -d --build
```

3. Start the NATS server:

```bash
docker compose --env-file .env -f docker/m8flow-nats-docker-compose.yml up -d
```

The server listens on host port `M8FLOW_NATS_PORT` (default `6845`) and serves its monitoring endpoints on `M8FLOW_NATS_MONITORING_PORT` (default `6851`). There is no separate NATS UI; use **System → NATS** in m8flow-designer.

If the main stack is already running without the profile, rerun step 2 so `m8flow-nats-consumer` starts.

---

## Triggering a Workflow

```bash
curl -X POST "http://localhost:6840/v1.0/m8flow/events/m8flow-trigger" \
  -H "Content-Type: application/json" \
  -H "X-M8FLOW-NATS-API-Key: <key from Setup > API keys>" \
  -d '{"processIdentifier": "group-name/process-model-name", "data": {"invoice_id": 9921}}'
```

The response carries the created process instance, or the reason none was created. The instance's initiator is the user who created the API key.

---

## Runbook: triggers dropped as `rejected_stale`

A signed trigger is only accepted within `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` (default 300) of its `issued_at`, so a captured event cannot be replayed later. The same rule drops real triggers that waited in the stream longer than that, typically while this consumer was down. Each one is recorded with outcome `rejected_stale`, kept apart from `rejected_auth` (bad or missing signature) so the two can be told apart.

**Symptoms.** The caller got a response with `process_instance: null` (the backend stopped waiting for the reply), and no instance was started. **System → NATS → Events** lists the event as *Rejected: stale*, and the "Failures by outcome" panel of the *M8Flow NATS Trigger Consumer Overview* dashboard shows a `rejected_stale` series.

**Alert.** Alert on any occurrence, for example:

```promql
sum(increase(nats_consumer_processing_failures_total{job="m8flow-nats-consumer", outcome="rejected_stale"}[10m])) > 0
```

**Response.**
1. Check the consumer is running and connected (`docker logs m8flow-nats-consumer`). A burst right after it restarts means the stream held triggers from the outage.
2. Ask the affected integrations to resend the dropped triggers; each resend is signed afresh, and the dropped copies never start late, so a resend does not duplicate them.
3. If outages longer than the window are expected, raise `M8FLOW_NATS_TRIGGER_MAX_AGE_SECONDS` on the consumer. A longer window also lets a captured event be replayed for longer whenever the dedup bucket (`M8FLOW_NATS_DEDUP_TTL`) has forgotten it or is unavailable.
4. Steady `rejected_stale` with the consumer healthy points at clock skew: compare the backend and consumer host clocks.
