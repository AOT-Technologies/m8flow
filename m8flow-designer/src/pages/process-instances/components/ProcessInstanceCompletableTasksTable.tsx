// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';

import i18n from '@/i18n';
import {
  fetchProcessInstancePendingTasks,
  type ProcessInstancePendingTaskRow,
  type WaitingFor,
} from '@/lib/processInstancesApi';
import { Alert } from '@/components/library/alert/Alert';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';

export type ProcessInstanceCompletableTasksTableProps = {
  instanceId: number;
  tenantId?: string | null;
  /** When set, skip the network fetch (page-shell prototype / tests). */
  tasks?: ProcessInstancePendingTaskRow[] | null;
};

function taskLabel(task: ProcessInstancePendingTaskRow): string {
  const title = task.task_title?.trim();
  return title || task.task_name;
}

export function formatWaitingFor(
  waiting: WaitingFor | null | undefined,
  lane?: string | null,
): string {
  if (waiting) {
    if (waiting.type === 'group') return i18n.t('processInstances.openTasks.waitingForGroup', { label: waiting.label });
    if (waiting.type === 'initiator') {
      return i18n.t('processInstances.openTasks.waitingForInitiator', { label: waiting.label });
    }
    return waiting.label;
  }
  return lane?.trim() || '—';
}

/**
 * Open tasks — every incomplete human task on this instance and who it is
 * waiting for. Go (opens `/task-review/{human_task_id}`) only on rows the
 * viewer can complete. (Named for its origin as "Tasks I can complete".)
 */
export function ProcessInstanceCompletableTasksTable({
  instanceId,
  tenantId = null,
  tasks: tasksOverride,
}: ProcessInstanceCompletableTasksTableProps) {
  const { t } = useTranslation();
  const [tasks, setTasks] = useState<ProcessInstancePendingTaskRow[]>(tasksOverride ?? []);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(tasksOverride === undefined);

  useEffect(() => {
    if (tasksOverride !== undefined) {
      setTasks(tasksOverride ?? []);
      setLoading(false);
      setError(null);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchProcessInstancePendingTasks(instanceId, tenantId)
      .then((payload) => {
        if (!cancelled) setTasks(payload);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : i18n.t('processInstances.loadTasksError'));
          setTasks([]);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [instanceId, tenantId, tasksOverride]);

  const columns: DataTableColumn<ProcessInstancePendingTaskRow>[] = [
    {
      key: 'task',
      header: t('processInstances.fields.task'),
      width: 'minmax(160px,2fr)',
      className: 'text-[14.5px] font-semibold text-foreground',
      render: (task) => taskLabel(task),
    },
    {
      key: 'waitingFor',
      header: t('processInstances.openTasks.waitingFor'),
      width: 'minmax(0,200px)',
      className: 'text-[13.5px] text-muted-foreground',
      render: (task) => (
        <span title={task.waiting_for?.usernames.join(', ') || undefined}>
          {formatWaitingFor(task.waiting_for, task.lane_name)}
        </span>
      ),
    },
    {
      key: 'actions',
      header: t('common.actions'),
      width: 'minmax(0,100px)',
      className: 'text-right',
      render: (task) =>
        task.can_complete ? (
          <div className="flex justify-end">
            <Button asChild variant="pill-info" size="pill">
              <Link to={`/task-review/${task.id}`}>{t('processInstances.openTasks.go')}</Link>
            </Button>
          </div>
        ) : null,
    },
  ];

  const notice =
    tasks.length === 0
      ? t('processInstances.openTasks.noOpenTasks')
      : tasks.some((task) => task.can_complete)
        ? null
        : t('processInstances.openTasks.noneAssigned');

  return (
    <section>
      <h2 className="mb-3 font-display text-[19px] font-semibold text-foreground">{t('processInstances.openTasks.title')}</h2>
      {!loading && !error && notice ? (
        <Alert tone="info" className="mb-3">
          {notice}
        </Alert>
      ) : null}
      {loading || error || tasks.length > 0 ? (
        <Card variant="bordered" className="overflow-x-auto">
          {error ? (
            <p className="px-[22px] py-4 text-sm text-destructive" role="alert">
              {error}
            </p>
          ) : null}

          {loading ? (
            <p className="px-[22px] py-8 text-sm text-muted-foreground" aria-busy="true">
              {t('processInstances.loadingTasks')}
            </p>
          ) : tasks.length > 0 ? (
            <DataTable
              columns={columns}
              rows={tasks}
              getRowKey={(task) => task.id}
              emptyState=""
              minWidth="520px"
            />
          ) : null}
        </Card>
      ) : null}
    </section>
  );
}
