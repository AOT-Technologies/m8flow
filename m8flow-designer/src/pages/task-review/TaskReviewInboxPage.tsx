// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { ArrowDown, ArrowUp } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';

import i18n from '@/i18n';
import { useActiveTenant } from '@/components/session/hooks';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { ListScrollArea } from '@/components/library/list-scroll-area/ListScrollArea';
import { Pagination } from '@/components/library/pagination/Pagination';
import { Pill } from '@/components/library/pill/Pill';
import { processInstanceStatusToPillProps } from '@/components/library/pill/processInstanceStatusToPillProps';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { DEFAULT_PAGE_SIZE, LIST_QUERY_KEYS, PAGE_SIZE_OPTIONS, readPageSize, useListParams } from '@/lib/listState';
import { formatDateTime, formatRelativeTime } from '@/lib/relativeTime';
import {
  fetchTaskReviewList,
  type TaskReviewAssignmentFilter,
  type TaskReviewListItem,
  type TaskReviewPagination,
  type TaskReviewSort,
} from '@/lib/tasksApi';

/** Tasks created within this window get a "New" pill. */
const NEW_TASK_WINDOW_SECONDS = 60 * 60;
/** Silent refetch so new tasks surface without a page refresh. */
const REFRESH_INTERVAL_MS = 30_000;

function isNewTask(task: TaskReviewListItem): boolean {
  const createdAt = task.created_at ? Date.parse(task.created_at) : Number.NaN;
  return (
    Number.isFinite(createdAt) &&
    Date.now() - createdAt < NEW_TASK_WINDOW_SECONDS * 1000
  );
}

/**
 * Task Review — "My tasks" inbox. Wired to GET /m8flow/task-review
 * (the caller's pending human tasks; super-admin sees every tenant's,
 * narrowable via the sidebar tenant selector). Rows open the review detail
 * at `/task-review/:taskId`. Same outlet-context tenant-scoping + fetch
 * state-machine as ProcessInstancesPage; super-admin is NOT forced to pick a
 * concrete tenant here (the backend returns all-tenant pending tasks).
 */
export default function TaskReviewInboxPage() {
  const { t } = useTranslation();
  const { scopedTenantId, isSuperAdmin } = useActiveTenant();
  const navigate = useNavigate();

  const [tasks, setTasks] = useState<TaskReviewListItem[]>([]);
  const [pagination, setPagination] = useState<TaskReviewPagination | null>(null);
  const { params, update, setPage, clear, isFiltered } = useListParams({ keys: LIST_QUERY_KEYS['/task-review'] });
  const page = Math.max(1, Number(params.get('page')) || 1);
  const perPage = readPageSize(params);
  const sort: TaskReviewSort = params.get('sort') === 'oldest' ? 'oldest' : 'newest';
  const assignment = params.get('assignment') as TaskReviewAssignmentFilter | null;
  const [canManageAssignments, setCanManageAssignments] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    // Ticks never overlap (a slow poll can't land after a newer one); param
    // changes are already isolated by `cancelled`.
    let inFlight = false;
    const load = (background: boolean) => {
      if (inFlight) return;
      inFlight = true;
      fetchTaskReviewList({ page, perPage, tenantId: scopedTenantId ?? undefined, sort, assignment: assignment ?? undefined })
        .then(({ results, pagination: pg, can_manage_assignments }) => {
          if (!cancelled) {
            setTasks(results);
            setPagination(pg);
            setCanManageAssignments(can_manage_assignments === true);
            setError(null);
          }
        })
        .catch((err: unknown) => {
          // A failed background poll keeps the last good list on screen.
          if (!cancelled && !background) {
            setError(err instanceof Error ? err.message : i18n.t('taskReview.inbox.loadError'));
            setTasks([]);
            setPagination(null);
          }
        })
        .finally(() => {
          inFlight = false;
          if (!cancelled) setLoading(false);
        });
    };

    load(false);
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') load(true);
    }, REFRESH_INTERVAL_MS);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [scopedTenantId, page, perPage, sort, assignment]);

  const toggleSort = () => update({ sort: sort === 'newest' ? 'oldest' : null });
  const SortIcon = sort === 'newest' ? ArrowDown : ArrowUp;

  const total = pagination?.total ?? tasks.length;

  const columns: DataTableColumn<TaskReviewListItem>[] = [
    {
      key: 'task',
      header: t('taskReview.inbox.columns.task'),
      width: 'minmax(200px,2fr)',
      className: 'font-medium text-foreground',
      render: (task) => (
        <span className="inline-flex items-center gap-2">
          {task.task_title || task.task_name}
          {isNewTask(task) ? (
            <Pill tone="info" dot={false}>
              {t('taskReview.inbox.newBadge')}
            </Pill>
          ) : null}
        </span>
      ),
    },
    {
      key: 'process',
      header: t('taskReview.inbox.columns.process'),
      width: 'minmax(160px,1.2fr)',
      className: 'text-muted-foreground',
      render: (task) => task.process_model_display_name,
    },
    {
      key: 'submittedBy',
      header: t('taskReview.inbox.columns.submittedBy'),
      width: 'minmax(0,140px)',
      className: 'text-muted-foreground',
      render: (task) => task.submitted_by ?? '—',
    },
    ...(isSuperAdmin
      ? [
          {
            key: 'tenant',
            header: t('taskReview.inbox.columns.tenant'),
            width: 'minmax(0,140px)',
            className: 'text-muted-foreground',
            render: (task: TaskReviewListItem) => task.tenant_name ?? '—',
          },
        ]
      : []),
    {
      key: 'assignee',
      header: t('taskReview.assignment.owner'),
      width: 'minmax(120px,1fr)',
      render: (task) => {
        const owner = task.assigned_to_me ? t('taskReview.assignment.me') : task.assigned_to;
        if (!owner) return t('taskReview.assignment.unassigned');
        return task.claimed_at
          ? t('taskReview.assignment.withOwnerSince', { name: owner, time: formatDateTime(task.claimed_at) })
          : t('taskReview.assignment.withOwner', { name: owner });
      },
    },
    {
      key: 'status',
      header: t('common.status'),
      width: 'minmax(0,140px)',
      render: (task) => <Pill {...processInstanceStatusToPillProps(task.status)} />,
    },
    {
      key: 'created',
      header: (
        <button
          type="button"
          className="inline-flex items-center gap-1 tracking-[0.06em] uppercase text-foreground"
          onClick={toggleSort}
          aria-label={
            sort === 'newest' ? t('taskReview.inbox.sortByCreatedNewest') : t('taskReview.inbox.sortByCreatedOldest')
          }
          data-testid="task-review-sort-created"
        >
          {t('taskReview.inbox.columns.created')}
          <SortIcon className="size-3" aria-hidden />
        </button>
      ),
      width: 'minmax(0,120px)',
      className: 'text-muted-foreground',
      render: (task) =>
        task.created_at != null ? formatRelativeTime(task.created_at) : '—',
    },
  ];

  return (
    <main className="flex h-screen min-w-0 flex-1 flex-col overflow-y-auto px-11 py-10">
      <div className="mb-7 flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="font-display text-[32px] font-semibold tracking-tight">{t('taskReview.title')}</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {t('taskReview.inbox.subtitle')}
          </p>
        </div>
        <label className="grid gap-1 text-sm">
          {t('taskReview.assignment.filter')}
          <select className="rounded-md border bg-background p-2" value={assignment ?? 'all'}
            onChange={(event) => update({ assignment: event.target.value === 'all' ? null : event.target.value })}>
            <option value="all">{t('taskReview.assignment.all')}</option>
            <option value="unassigned">{t('taskReview.assignment.unassigned')}</option>
            <option value="mine">{t('taskReview.assignment.mine')}</option>
            {canManageAssignments || assignment === 'team' ? (
              <option value="team">{t('taskReview.assignment.team')}</option>
            ) : null}
          </select>
        </label>
        {isFiltered && (
          <Button type="button" variant="ghost" size="sm" onClick={clear}>
            {t('common.clearFilters')}
          </Button>
        )}
      </div>

      <Card variant="bordered" className="min-h-80 flex-1">
        <ListScrollArea ready={!loading}>
          <div aria-busy={loading}>
            {error ? (
              <p className="px-6 py-4 text-sm text-destructive" role="alert">
                {error}
              </p>
            ) : null}

            {loading ? (
              <p className="px-6 py-6 text-sm text-muted-foreground">{t('common.loading')}</p>
            ) : null}

            {!loading && !error && tasks.length === 0 ? (
              <p className="px-6 py-6 text-sm text-muted-foreground">{t('taskReview.inbox.empty')}</p>
            ) : null}

            {!loading && !error && tasks.length > 0 ? (
              <DataTable
                columns={columns}
                rows={tasks}
                getRowKey={(task) => task.id}
                onRowClick={(task) => navigate(`/task-review/${task.id}`)}
                className="overflow-visible text-sm"
                minWidth="640px"
              />
            ) : null}
          </div>
        </ListScrollArea>

        {!loading && !error && total > 0 ? (
          <div className="border-t border-border px-[22px] py-3.5">
            <Pagination
              page={page}
              onPageChange={setPage}
              totalItems={total}
              pageSize={perPage}
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              onPageSizeChange={(value) => update({ perPage: value === DEFAULT_PAGE_SIZE ? null : String(value) })}
            />
          </div>
        ) : null}
      </Card>
    </main>
  );
}
