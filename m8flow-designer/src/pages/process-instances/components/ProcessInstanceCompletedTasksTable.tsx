// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import i18n from '@/i18n';
import {
  fetchProcessInstanceCompletedTasks,
  type ProcessInstanceCompletedTaskRow,
  type ProcessInstanceCompletedTasksResponse,
} from '@/lib/processInstancesApi';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { Card } from '@/components/ui/card';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';

export type ProcessInstanceCompletedTasksTableProps = {
  instanceId: number;
  tenantId?: string | null;
  /** When set, skip the network fetch (page-shell prototype / tests). */
  data?: ProcessInstanceCompletedTasksResponse | null;
};

type SubTab = 'completedByMe' | 'allCompleted';

function taskLabel(task: ProcessInstanceCompletedTaskRow): string {
  const title = task.task_title?.trim();
  return title || task.task_name;
}

function completedBy(task: ProcessInstanceCompletedTaskRow): string {
  const name = task.completed_by?.trim();
  return name || '—';
}

/** UTC `YYYY-MM-DD HH:MM:SS` matching Events; not a link. */
function formatTimestamp(timestamp: string | null | undefined): string {
  if (timestamp == null) {
    return '—';
  }
  const d = new Date(timestamp);
  if (Number.isNaN(d.getTime())) {
    return '—';
  }
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

const EMPTY: ProcessInstanceCompletedTasksResponse = {
  completed_by_me: [],
  all_completed: [],
};

/**
 * Tasks tab body for process instance detail: Completed by me / All
 * completed. Fetches GET /m8flow/process-instances/{id}/completed-tasks.
 * Task is title else name, never owner. Empty "Completed by me" uses the
 * mockup sentence. All-completed empty copy stays fog (headers only).
 */
export function ProcessInstanceCompletedTasksTable({
  instanceId,
  tenantId = null,
  data: dataOverride,
}: ProcessInstanceCompletedTasksTableProps) {
  const { t } = useTranslation();
  const [data, setData] = useState<ProcessInstanceCompletedTasksResponse>(dataOverride ?? EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(dataOverride === undefined);
  const [subTab, setSubTab] = useState<SubTab>('completedByMe');

  useEffect(() => {
    if (dataOverride !== undefined) {
      setData(dataOverride ?? EMPTY);
      setLoading(false);
      setError(null);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchProcessInstanceCompletedTasks(instanceId, tenantId)
      .then((payload) => {
        if (!cancelled) setData(payload);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : i18n.t('processInstances.loadTasksError'));
          setData(EMPTY);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [instanceId, tenantId, dataOverride]);

  const rows = subTab === 'completedByMe' ? data.completed_by_me : data.all_completed;
  const showMineEmpty = !loading && !error && subTab === 'completedByMe' && rows.length === 0;

  const columns: DataTableColumn<ProcessInstanceCompletedTaskRow>[] = [
    {
      key: 'task',
      header: t('processInstances.fields.task'),
      width: 'minmax(160px,2fr)',
      className: 'text-[14px] text-foreground',
      render: (task) => taskLabel(task),
    },
    {
      key: 'completedBy',
      header: t('processInstances.completedTasks.completedBy'),
      width: 'minmax(0,140px)',
      className: 'text-[13px] text-muted-foreground',
      render: (task) => completedBy(task),
    },
    {
      key: 'updated_at',
      header: t('processInstances.fields.timestamp'),
      width: 'minmax(0,160px)',
      render: (task) => (
        <time
          className="font-mono text-[12.5px] text-muted-foreground"
          dateTime={task.updated_at != null ? new Date(task.updated_at).toISOString() : undefined}
        >
          {formatTimestamp(task.updated_at)}
        </time>
      ),
    },
  ];

  return (
    <section>
      <Tabs value={subTab} onValueChange={(value) => setSubTab(value as SubTab)} className="mb-4">
        <TabsList className="gap-[22px]">
          <TabsTrigger
            value="completedByMe"
            className="text-[14.5px] data-[state=active]:border-info data-[state=active]:text-info"
          >
            {t('processInstances.completedTasks.completedByMe')}
          </TabsTrigger>
          <TabsTrigger
            value="allCompleted"
            className="text-[14.5px] data-[state=active]:border-info data-[state=active]:text-info"
          >
            {t('processInstances.completedTasks.allCompleted')}
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {error ? (
        <p className="py-4 text-sm text-destructive" role="alert">
          {error}
        </p>
      ) : null}

      {loading ? (
        <p className="py-8 text-sm text-muted-foreground" aria-busy="true">
          {t('processInstances.loadingTasks')}
        </p>
      ) : null}

      {showMineEmpty ? (
        <p className="m-0 text-[13.5px] text-muted-foreground italic">
          {t('processInstances.completedTasks.emptyMine')}
        </p>
      ) : null}

      {!loading && !showMineEmpty ? (
        <Card variant="bordered" className="overflow-x-auto">
          <DataTable
            columns={columns}
            rows={rows}
            getRowKey={(task) => task.id}
            emptyState=""
            minWidth="560px"
          />
        </Card>
      ) : null}
    </section>
  );
}
