// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useSearchParams } from 'react-router-dom';

import i18n from '@/i18n';
import { checkPermissions } from '@/lib/api';
import { fetchProcessInstanceTask, type ProcessInstanceTaskState } from '@/lib/processInstancesApi';
import { Alert } from '@/components/library/alert/Alert';
import { Modal } from '@/components/library/modal/Modal';
import { formatEventTimestamp } from './ProcessInstanceEventsTable';

export type ProcessInstanceTaskModalProps = {
  instanceId: number;
  tenantId?: string | null;
  /** Null = closed. */
  task: ProcessInstanceTaskState | null;
  onClose: () => void;
};

/** Diagram task click: identity, state and the task's data as JSON. */
export function ProcessInstanceTaskModal({ instanceId, tenantId = null, task, onClose }: ProcessInstanceTaskModalProps) {
  const { t } = useTranslation();
  const [data, setData] = useState<Record<string, unknown> | null>(null);
  const [responseBody, setResponseBody] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [denied, setDenied] = useState(false);

  useEffect(() => {
    if (!task) return undefined;
    let cancelled = false;
    setData(null);
    setResponseBody(null);
    setError(null);
    setDenied(false);
    // Task data has its own grant (read-task-data); ask before fetching.
    const taskDataUri = `/task-data/${instanceId}`;
    checkPermissions({ [taskDataUri]: ['GET'] })
      .then((permissions) => {
        if (cancelled) return;
        if (!permissions[taskDataUri]?.GET) {
          setDenied(true);
          return;
        }
        return fetchProcessInstanceTask(instanceId, task.guid, tenantId).then((detail) => {
          if (cancelled) return;
          setData(detail.data ?? {});
          setResponseBody(detail.error?.response_body ?? null);
        });
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : i18n.t('processInstances.taskModal.loadError'));
      });
    return () => {
      cancelled = true;
    };
  }, [instanceId, task, tenantId]);

  const [searchParams] = useSearchParams();
  const canTimeTravel = task?.state === 'COMPLETED' || task?.state === 'ERROR';
  // Keeps a called-process view (bpmn_process_identifier) when time-travelling.
  const timeTravelSearch = new URLSearchParams(searchParams);
  if (task) timeTravelSearch.set('to_task_guid', task.guid);
  const calledProcessId = task?.called_process_identifier;
  const taskError = task?.error;

  return (
    <Modal
      open={task !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={task ? `${task.bpmn_name || task.bpmn_identifier} (${task.typename})` : ''}
      size="md"
    >
      {task ? (
        <div className="flex min-h-0 flex-1 flex-col gap-3 text-[13.5px]">
          <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5">
            <dt className="text-muted-foreground">{t('processInstances.taskModal.state')}</dt>
            <dd>{task.state}</dd>
            <dt className="text-muted-foreground">{t('processInstances.taskModal.identifier')}</dt>
            <dd className="font-mono text-[12.5px]">{task.bpmn_identifier}</dd>
            <dt className="text-muted-foreground">{t('processInstances.taskModal.guid')}</dt>
            <dd className="break-all font-mono text-[12.5px]">{task.guid}</dd>
          </dl>
          {taskError ? (
            <>
              <div className="font-semibold text-destructive">{t('processInstances.taskModal.error.title')}</div>
              <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5">
                <dt className="text-muted-foreground">{t('processInstances.taskModal.error.code')}</dt>
                <dd className="break-all font-mono text-[12.5px]">{taskError.code ?? '—'}</dd>
                <dt className="text-muted-foreground">{t('processInstances.events.errorDetails.message')}</dt>
                <dd className="whitespace-pre-wrap break-words">{taskError.message ?? '—'}</dd>
                <dt className="text-muted-foreground">{t('processInstances.taskModal.error.task')}</dt>
                <dd className="break-words">
                  {taskError.task_name ? `${taskError.task_name} (${taskError.task_id})` : taskError.task_id}
                </dd>
                <dt className="text-muted-foreground">{t('processInstances.fields.timestamp')}</dt>
                <dd className="font-mono text-[12.5px]">{formatEventTimestamp(taskError.time)}</dd>
                {responseBody ? (
                  <>
                    <dt className="text-muted-foreground">{t('processInstances.taskModal.error.responseBody')}</dt>
                    <dd className="max-h-[200px] overflow-auto whitespace-pre-wrap break-all font-mono text-[12px]">
                      {responseBody}
                    </dd>
                  </>
                ) : null}
              </dl>
            </>
          ) : null}
          {calledProcessId ? (
            <Link
              to={{ search: `?bpmn_process_identifier=${encodeURIComponent(calledProcessId)}` }}
              onClick={onClose}
              className="font-semibold text-info hover:underline"
            >
              {t('processInstances.taskModal.openCalledProcess')}
            </Link>
          ) : null}
          {canTimeTravel ? (
            <Link
              to={{ search: `?${timeTravelSearch.toString()}` }}
              onClick={onClose}
              className="font-semibold text-info hover:underline"
            >
              {t('processInstances.taskModal.viewAtTime')}
            </Link>
          ) : null}
          <div className="font-semibold text-foreground">{t('processInstances.taskModal.taskData')}</div>
          {denied ? (
            <p className="text-muted-foreground">{t('processInstances.taskModal.noPermission')}</p>
          ) : error ? (
            <Alert tone="error">{error}</Alert>
          ) : data === null ? (
            <p className="text-muted-foreground" aria-busy="true">
              {t('processInstances.taskModal.loading')}
            </p>
          ) : Object.keys(data).length === 0 ? (
            <p className="text-muted-foreground">{t('processInstances.taskModal.empty')}</p>
          ) : (
            <pre className="max-h-[420px] min-h-0 overflow-auto rounded-md bg-muted p-3 font-mono text-[12px] leading-relaxed">
              {JSON.stringify(data, null, 2)}
            </pre>
          )}
        </div>
      ) : null}
    </Modal>
  );
}
