// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { Alert } from '@/components/library/alert/Alert';
import { ConfirmDialog } from '@/components/library/confirm-dialog/ConfirmDialog';
import { Button } from '@/components/ui/button';
import {
  fetchTaskRetryAvailability,
  retryFailedTaskRun,
  type ProcessInstanceTaskState,
  type TaskRetryAvailability,
} from '@/lib/processInstancesApi';

type FailedTaskRetryPanelProps = {
  instanceId: number;
  tenantId?: string | null;
  task: ProcessInstanceTaskState;
  onRetried: () => Promise<void>;
};

function timestamp(value: string | null): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
}

export function FailedTaskRetryPanel({ instanceId, tenantId, task, onRetried }: FailedTaskRetryPanelProps) {
  const { t } = useTranslation();
  const taskRunId = task.task_run_id || task.guid;
  const [availability, setAvailability] = useState<TaskRetryAvailability | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setAvailability(null);
    setLoadError(null);
    setRetryError(null);
    setRefreshError(null);
    fetchTaskRetryAvailability(instanceId, taskRunId, tenantId)
      .then((result) => {
        if (!cancelled) setAvailability(result);
      })
      .catch((error: unknown) => {
        if (!cancelled) setLoadError(error instanceof Error ? error.message : t('processInstances.detail.retry.loadError'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [instanceId, taskRunId, tenantId, t]);

  async function handleRetry() {
    if (retrying || !availability?.available) return;
    setRetrying(true);
    setRetryError(null);
    setRefreshError(null);
    try {
      await retryFailedTaskRun(instanceId, taskRunId, tenantId);
    } catch (error: unknown) {
      setRetryError(error instanceof Error ? error.message : t('processInstances.detail.retry.actionError'));
      setConfirming(false);
      // The server can reject a retry after the availability request (for
      // example, another operator consumed the final attempt in between).
      // Refresh the authoritative state so the panel cannot leave a stale
      // enabled action on screen.
      setAvailability(null);
      try {
        setAvailability(await fetchTaskRetryAvailability(instanceId, taskRunId, tenantId));
      } catch {
        // Keep the original retry error visible if the follow-up read also fails.
      }
      setRetrying(false);
      return;
    }

    // The retry is committed. Keep it distinct from the best-effort reads that
    // update the page afterward, so a refresh failure cannot invite a duplicate retry.
    setConfirming(false);
    setAvailability(null);
    try {
      await onRetried();
      setAvailability(await fetchTaskRetryAvailability(instanceId, taskRunId, tenantId));
    } catch {
      setRefreshError(t('processInstances.detail.retry.refreshError'));
    } finally {
      setRetrying(false);
    }
  }

  return (
    <section className="mt-3 rounded-lg border border-border p-4" aria-label={t('processInstances.detail.retry.title')}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold">{t('processInstances.detail.retry.task', { task: task.bpmn_name || task.bpmn_identifier })}</h2>
          {availability?.attempt_limit != null ? (
            <p className="mt-1 text-sm text-muted-foreground">
              {t('processInstances.detail.retry.count', {
                used: availability.attempts_used ?? 0,
                limit: availability.attempt_limit,
                remaining: availability.attempts_remaining ?? 0,
              })}
            </p>
          ) : null}
        </div>
        {!loading && !refreshError && availability?.available ? (
          <Button type="button" variant="outline" onClick={() => setConfirming(true)} disabled={retrying}>
            {t('processInstances.detail.retry.action')}
          </Button>
        ) : null}
      </div>

      {loading ? <p className="mt-2 text-sm text-muted-foreground">{t('processInstances.detail.retry.loading')}</p> : null}
      {loadError ? <Alert tone="error" className="mt-3">{loadError}</Alert> : null}
      {retryError ? <Alert tone="error" className="mt-3">{retryError}</Alert> : null}
      {refreshError ? <Alert tone="error" className="mt-3">{refreshError}</Alert> : null}
      {!loading && availability && !availability.available ? (
        <p className="mt-2 text-sm text-muted-foreground">
          {t(`processInstances.detail.retry.reasons.${availability.attempt_limit === 0 ? 'retry_disabled' : availability.reason ?? 'unavailable'}`, {
            defaultValue: t('processInstances.detail.retry.unavailable'),
          })}
        </p>
      ) : null}

      {availability?.attempts.length ? (
        <div className="mt-3">
          <h3 className="text-sm font-medium">{t('processInstances.detail.retry.history')}</h3>
          <ul className="mt-1 space-y-1 text-sm text-muted-foreground">
            {availability.attempts.map((attempt) => (
              <li key={`${taskRunId}-${attempt.attempt_number}`}>
                {t('processInstances.detail.retry.attempt', {
                  number: attempt.attempt_number,
                  outcome: t(`processInstances.detail.retry.outcomes.${attempt.outcome}`, { defaultValue: attempt.outcome }),
                  started: timestamp(attempt.started_at),
                })}
                {attempt.failure_type ? ` — ${attempt.failure_type}` : ''}
                {attempt.actor ? ` — ${attempt.actor}` : ''}
                {attempt.failure_message ? (
                  <span className="mt-1 block whitespace-pre-wrap break-words text-destructive">
                    {attempt.failure_message}
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <ConfirmDialog
        open={confirming}
        onOpenChange={(open) => {
          if (!retrying) setConfirming(open);
        }}
        title={t('processInstances.detail.retry.confirmTitle')}
        description={t('processInstances.detail.retry.confirmDescription')}
        confirmLabel={retrying ? t('processInstances.detail.retry.retrying') : t('processInstances.detail.retry.action')}
        pending={retrying}
        tone="default"
        onConfirm={() => void handleRetry()}
      />
    </section>
  );
}
