// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from 'react';
import {
  CircleSlash,
  ExternalLink,
  Folder,
  PauseCircle,
  Plus,
  Send,
  Trash2,
} from 'lucide-react';
import type { ParseKeys } from 'i18next';
import { Trans, useTranslation } from 'react-i18next';

import {
  ApiError,
  type ProcessModelListItem,
  type ProcessModelStatus,
} from '@/lib/api';
import { canPublishAgain } from '@/lib/dmnLibraryApi';
import { literalTransValues } from '@/i18n';
import { ActionMenu } from '@/components/library/action-menu/ActionMenu';
import { ConfirmDialog } from '@/components/library/confirm-dialog/ConfirmDialog';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { ListScrollArea } from '@/components/library/list-scroll-area/ListScrollArea';
import { Pagination } from '@/components/library/pagination/Pagination';
import { EmptyState } from '@/components/library/empty-state/EmptyState';
import { ProcessModelVersionStatus } from '@/pages/process-model-detail/components/ProcessModelVersionStatus';
import {
  normalizeProcessModelStatus,
} from '@/components/library/pill/processModelStatusToPillProps';
import { SearchBar } from '@/components/library/search-bar/SearchBar';
import { SortDropdown } from '@/components/library/sort-dropdown/SortDropdown';
import type { ProcessInstanceOwnerOption } from '@/lib/processInstancesApi';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { DEFAULT_PAGE_SIZE, LIST_QUERY_KEYS, PAGE_SIZE_OPTIONS, readPageSize, useListParams } from '@/lib/listState';
import { formatRelativeTime } from '@/lib/relativeTime';
import { cn } from '@/lib/utils';

const SORT_OPTIONS: { value: string; labelKey: ParseKeys }[] = [
  { value: 'desc', labelKey: 'processes.list.sortNewest' },
  { value: 'asc', labelKey: 'processes.list.sortOldest' },
];

const STATUS_FILTER_OPTIONS: { value: string; labelKey: ParseKeys }[] = [
  { value: 'all', labelKey: 'processes.list.filterAll' },
  { value: 'published', labelKey: 'common.modelStatus.published' },
  { value: 'draft', labelKey: 'common.modelStatus.draft' },
  { value: 'paused', labelKey: 'common.modelStatus.paused' },
];

// Process-model rows do not currently expose an owner field. The owner
// dropdown therefore uses stable ids supplied by the owner-options endpoint.
const OWNER_FILTER_ALL_VALUE = 'all';

type StatusFilter = 'all' | ProcessModelStatus;

export type ProcessesModelsListProps = {
  models: ProcessModelListItem[];
  loading?: boolean;
  error?: string | null;
  /** Active group filter id from `?group=`; null = all groups. */
  groupFilter?: string | null;
  /** Owning tenant for a qualified All-Tenants group selection. */
  groupTenantId?: string | null;
  /** Label for the active group (display name or id); used when it isn't in `groups`. */
  scopeLabel?: string;
  /** Options for the Group filter dropdown. */
  groups?: { id: string; label: string; tenantId?: string }[];
  groupsLoading?: boolean;
  groupsError?: string | null;
  onRetryGroups?: () => void;
  /** Process initiators with stable ids and display usernames. */
  owners?: ProcessInstanceOwnerOption[];
  ownerFilter?: string;
  onOwnerFilterChange?: (value: string) => void;
  /** Total models before client search (for empty-state copy). */
  totalUnfilteredCount?: number;
  onClearGroupFilter?: () => void;
  onOpenModel?: (model: ProcessModelListItem) => void;
  onFilterByGroup?: (groupId: string, tenantId?: string) => void;
  /** Starts an instance from the model; parent handles navigation. */
  onStartModel?: (model: ProcessModelListItem) => void;
  startPending?: boolean;
  mayStart?: (model: ProcessModelListItem) => boolean;
  mayPublish?: (model: ProcessModelListItem) => boolean;
  mayChangeStatus?: boolean;
  /** Deletes the model. Should reject (throw) on failure so the confirmation
   * dialog can surface the reason (e.g. a 409 when instances still exist). */
  onDeleteModel?: (model: ProcessModelListItem) => Promise<void> | void;
  /** Opens the create dialog. Absent for viewers / super-admin. */
  onCreateModel?: () => void;
  /** Opens the groups dialog (on the create form when allowed). Omitted without any group write permission. */
  onManageGroups?: () => void;
  /** All-Tenants super-admin view: adds a Tenant column so rows from
   * different tenants (which can share a model id) stay distinguishable. */
  showTenant?: boolean;
  /** Moves a model through the publish lifecycle. Absent for users who can't
   * manage processes, so they see no action that would 403. Should reject
   * (throw) on failure so the row can surface the reason. */
  onChangeModelStatus?: (
    model: ProcessModelListItem,
    status: ProcessModelStatus,
  ) => Promise<void> | void;
};

type SortDir = 'desc' | 'asc';

/**
 * Processes models list — matches Processes.dc.html list surface.
 * Presentational: parent owns fetch, tenant gating, and navigation.
 */
export function ProcessesModelsList({
  models,
  loading = false,
  error = null,
  groupFilter = null,
  groupTenantId = null,
  scopeLabel,
  groups = [],
  groupsLoading = false,
  groupsError = null,
  onRetryGroups,
  owners = [],
  ownerFilter = 'all',
  onOwnerFilterChange,
  totalUnfilteredCount,
  onClearGroupFilter,
  onOpenModel,
  onFilterByGroup,
  onStartModel,
  startPending = false,
  mayStart,
  mayPublish,
  mayChangeStatus = true,
  onDeleteModel,
  onCreateModel,
  onManageGroups,
  showTenant = false,
  onChangeModelStatus,
}: ProcessesModelsListProps) {
  const { t } = useTranslation();
  // Search / status / sort (and the page's owner filter) live in the URL; group is navigation, kept on Clear.
  const { params, update, setPage, clear, isFiltered } = useListParams({ keys: LIST_QUERY_KEYS['/processes'], keep: ['group', 'groupTenantId'] });
  const search = params.get('search') ?? '';
  const sortDir: SortDir = params.get('sort') === 'asc' ? 'asc' : 'desc';
  const statusParam = params.get('status');
  const statusFilter: StatusFilter =
    statusParam === 'published' || statusParam === 'draft' || statusParam === 'paused'
      ? statusParam
      : 'all';
  const setSearch = (value: string) => update({ search: value });
  const [statusError, setStatusError] = useState<string | null>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // Delete confirmation dialog state.
  const [deleteTarget, setDeleteTarget] = useState<ProcessModelListItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  async function confirmDelete() {
    if (!deleteTarget || !onDeleteModel) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await onDeleteModel(deleteTarget);
      setDeleteTarget(null);
    } catch (err: unknown) {
      // A 409 means the model still has instances (the backend's block) —
      // give that its own message rather than a generic failure.
      if (err instanceof ApiError && err.status === 409) {
        setDeleteError(t('processes.list.deleteDialog.conflict'));
      } else {
        setDeleteError(err instanceof Error ? err.message : t('processes.list.deleteDialog.failed'));
      }
    } finally {
      setDeleting(false);
    }
  }

  useEffect(() => {
    function onKeyDown(event: globalThis.KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        searchRef.current?.focus();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  async function changeStatus(model: ProcessModelListItem, status: ProcessModelStatus) {
    if (!onChangeModelStatus) return;
    setStatusError(null);
    try {
      await onChangeModelStatus(model, status);
    } catch (err: unknown) {
      const reason =
        err instanceof ApiError && err.serverMessage
          ? err.serverMessage
          : err instanceof Error
            ? err.message
            : t('processes.list.statusUpdateFailed');
      setStatusError(`${model.display_name}: ${reason}`);
    }
  }

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    let rows = models;
    if (statusFilter !== 'all') {
      rows = rows.filter((m) => normalizeProcessModelStatus(m.status) === statusFilter);
    }
    if (q) {
      rows = rows.filter(
        (m) =>
          m.display_name.toLowerCase().includes(q) ||
          m.id.toLowerCase().includes(q) ||
          m.group_display_name.toLowerCase().includes(q) ||
          m.group_id.toLowerCase().includes(q),
      );
    }
    const sorted = [...rows].sort((a, b) => {
      const aVal = a.last_run_at ? Date.parse(a.last_run_at) : -1;
      const bVal = b.last_run_at ? Date.parse(b.last_run_at) : -1;
      return sortDir === 'desc' ? bVal - aVal : aVal - bVal;
    });
    return sorted;
  }, [models, search, sortDir, statusFilter]);

  // The endpoint returns the whole catalog, so paging is client-side over the filtered rows.
  const perPage = readPageSize(params);
  const page = Math.min(Math.max(1, Number(params.get('page')) || 1), Math.max(1, Math.ceil(filtered.length / perPage)));
  const pageRows = filtered.slice((page - 1) * perPage, page * perPage);

  // Counts come off the already-fetched list rather than a second endpoint.
  const statusCounts = useMemo(() => {
    const counts = { all: models.length, published: 0, draft: 0, paused: 0 };
    for (const model of models) {
      const status = normalizeProcessModelStatus(model.status);
      if (status === 'published') counts.published += 1;
      else if (status === 'paused') counts.paused += 1;
      else counts.draft += 1;
    }
    return counts as Record<StatusFilter, number>;
  }, [models]);

  const resultCount = t('processes.list.modelCount', { count: filtered.length });
  const totalForEmpty = totalUnfilteredCount ?? models.length;
  const groupFilterOn = Boolean(groupFilter);
  const groupValue = (id: string, tenantId?: string | null) => JSON.stringify([tenantId ?? null, id]);
  const selectedGroupValue = groupFilter ? groupValue(groupFilter, groupTenantId) : '';
  const groupChoices = [
    ...groups.map((group) => ({ ...group, value: groupValue(group.id, group.tenantId) })),
    // Keep the trigger labelled when the active group isn't loaded (yet).
    ...(groupFilter && !groups.some((group) => groupValue(group.id, group.tenantId) === selectedGroupValue)
      ? [{ id: groupFilter, tenantId: groupTenantId ?? undefined, value: selectedGroupValue, label: scopeLabel ?? groupFilter }]
      : []),
  ];
  const isEmpty = !loading && !error && filtered.length === 0;

  function stopRowNav(event: MouseEvent) {
    event.stopPropagation();
  }

  function onSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Escape') {
      setSearch('');
      searchRef.current?.blur();
    }
  }

  const showRunMetrics = models.some((model) => model.runs_30d != null);
  const columns: DataTableColumn<ProcessModelListItem>[] = [
    ...(showTenant
      ? [
          {
            key: 'tenant',
            header: t('processes.list.columns.tenant'),
            width: '140px',
            className: 'truncate text-[13px] text-muted-foreground',
            render: (model: ProcessModelListItem) =>
              model.tenant_name || model.tenant_id || '—',
          } as DataTableColumn<ProcessModelListItem>,
        ]
      : []),
    {
      key: 'model',
      header: t('processes.list.columns.processModel'),
      width: 'minmax(220px,2.4fr)',
      render: (model) => (
        <div className="min-w-0">
          <div className="line-clamp-2 text-[14.5px] leading-snug font-semibold text-foreground">
            {model.display_name}
          </div>
          <button
            type="button"
            onClick={(e) => {
              stopRowNav(e);
              onFilterByGroup?.(model.group_id, showTenant ? model.tenant_id : undefined);
            }}
            className="mt-1 flex max-w-full items-center gap-1.5 text-left text-[12.5px] text-muted-foreground"
          >
            <Folder className="size-3.5 shrink-0" strokeWidth={1.8} />
            <span title={model.group_display_name || model.group_id} className="truncate">
              {model.group_display_name || model.group_id}
            </span>
          </button>
        </div>
      ),
    },
    {
      key: 'status',
      header: t('common.status'),
      width: '248px',
      render: (model) => <ProcessModelVersionStatus {...model} stacked />,
    },
    // Run metrics are tenant-wide; the backend sends null to callers who may see
    // only their own instances, so the columns follow the data.
    ...(showRunMetrics
      ? [
          {
            key: 'runs30d',
            header: t('processes.list.columns.runs30d'),
            width: '90px',
            className: 'font-mono text-[13px] text-muted-foreground',
            render: (model: ProcessModelListItem) => model.runs_30d,
          },
          {
            key: 'lastRun',
            header: t('processes.list.columns.lastRun'),
            width: '130px',
            className: 'whitespace-nowrap text-[13px] text-muted-foreground',
            render: (model: ProcessModelListItem) => formatRelativeTime(model.last_run_at),
          },
        ] as DataTableColumn<ProcessModelListItem>[]
      : []),
    {
      key: 'actions',
      header: t('common.actions'),
      width: '190px',
      className: 'text-right',
      render: (model) => (
        <div
          className="flex items-center justify-end gap-2"
          onClick={stopRowNav}
          onKeyDown={(e) => e.stopPropagation()}
        >
          {/* Start is only rendered for users who can manage processes
              (parent passes onStartModel); others don't see it rather
              than get a button that 403s. Draft and paused models are not
              startable at all (workflow.start refuses with a 409), so the
              button is hidden there too rather than offering a dead action. */}
          {onStartModel && (mayStart?.(model) ?? true) && normalizeProcessModelStatus(model.status) === 'published' ? (
            <Button
              type="button"
              variant="pill"
              size="pill"
              onClick={() => onStartModel(model)}
              disabled={startPending}
              className="px-3.5 py-1.5 text-[11.5px] shadow-none"
            >
              {t('processes.list.actions.start')}
            </Button>
          ) : null}
          <Button
            type="button"
            variant="pill-outline"
            size="pill"
            onClick={() => onOpenModel?.(model)}
            className="border px-3.5 py-1.5 text-[11.5px]"
          >
            {t('processes.list.actions.open')}
          </Button>
          <ActionMenu
            triggerLabel={t('common.moreActions')}
            items={[
              {
                label: t('processes.list.actions.open'),
                icon: <ExternalLink className="size-3.5" />,
                onSelect: () => onOpenModel?.(model),
              },
              // Lifecycle actions offer only the transitions the backend
              // accepts from the current status — draft has no Pause, since
              // pausing something never published is refused with a 400.
              ...(onChangeModelStatus && (normalizeProcessModelStatus(model.status) === 'paused'
                ? mayChangeStatus
                : (mayPublish?.(model) ?? true) && (model.status === 'draft' || canPublishAgain(model)))
                ? [
                    {
                      label:
                        normalizeProcessModelStatus(model.status) === 'paused'
                          ? t('processes.list.actions.resume')
                          : model.status === 'published'
                            ? t('common.modelVersions.publishChanges')
                            : t('processes.list.actions.publish'),
                      icon: <Send className="size-3.5" />,
                      onSelect: () => void changeStatus(model, 'published'),
                    },
                  ]
                : []),
              ...(onChangeModelStatus && mayChangeStatus && normalizeProcessModelStatus(model.status) === 'published'
                ? [
                    {
                      label: t('processes.list.actions.pause'),
                      icon: <PauseCircle className="size-3.5" />,
                      onSelect: () => void changeStatus(model, 'paused'),
                    },
                  ]
                : []),
              ...(onChangeModelStatus && mayChangeStatus && normalizeProcessModelStatus(model.status) !== 'draft'
                ? [
                    {
                      label: t('processes.list.actions.unpublish'),
                      icon: <CircleSlash className="size-3.5" />,
                      onSelect: () => void changeStatus(model, 'draft'),
                    },
                  ]
                : []),
              ...(onDeleteModel
                ? [
                    {
                      label: t('common.delete'),
                      icon: <Trash2 className="size-3.5" />,
                      destructive: true,
                      onSelect: () => setDeleteTarget(model),
                    },
                  ]
                : []),
            ]}
          />
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="mb-7 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-[32px] font-semibold tracking-tight text-foreground">{t('processes.list.title')}</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          {/* Filtering lives in the Group dropdown below; create/edit/delete
              live in their own dialog so the filter stays a plain filter. */}
          {onManageGroups ? (
            <Button
              type="button"
              variant="pill-outline"
              size="pill"
              onClick={onManageGroups}
              className="gap-2"
              data-testid="processes-new-group-button"
            >
              <Plus className="size-[15px]" strokeWidth={2.2} />
              {t('processes.newProcessGroup')}
            </Button>
          ) : null}
          {onCreateModel ? (
            <Button type="button" variant="pill" size="pill" onClick={onCreateModel} className="gap-2">
              <Plus className="size-[15px]" strokeWidth={2.2} />
              {t('processes.newProcessModel')}
            </Button>
          ) : null}
        </div>
      </div>

      <div className="flex flex-1 flex-col">
        <div className="mb-[18px] flex flex-wrap items-center gap-2.5">
          <SearchBar
            ref={searchRef}
            type="search"
            value={search}
            onChange={setSearch}
            onKeyDown={onSearchKeyDown}
            placeholder={t('processes.list.searchPlaceholder')}
            aria-label={t('processes.list.searchPlaceholder')}
            className="max-w-[420px] min-w-[220px] flex-1"
          />

          <SortDropdown
            label={t('processes.list.group')}
            options={[{ value: '', label: t('processes.allGroups') }, ...groupChoices]}
            value={selectedGroupValue}
            onChange={(value) => {
              if (!value) {
                onClearGroupFilter?.();
                return;
              }
              const group = groupChoices.find((choice) => choice.value === value);
              if (group) onFilterByGroup?.(group.id, group.tenantId);
            }}
            searchPlaceholder={t('processes.groups.searchLabel')}
            emptyLabel={t('processes.groups.noMatches')}
            className={cn('min-w-0 max-w-[280px]', groupFilterOn && 'border-nav-active/40 bg-nav-active/15')}
          />
          {groupFilterOn ? (
            <button
              type="button"
              onClick={onClearGroupFilter}
              className="px-1 text-[13px] text-info"
            >
              {t('processes.list.clear')}
            </button>
          ) : null}

          {groupsLoading ? (
            <span role="status" className="text-[13px] text-muted-foreground">
              {t('processes.list.group')}: {t('common.loading')}
            </span>
          ) : groupsError ? (
            <div className="flex items-center gap-2 text-sm text-destructive" role="alert">
              <span>{t('processes.page.loadGroupsFailed')}</span>
              {onRetryGroups ? (
                <Button type="button" variant="outline" size="sm" onClick={onRetryGroups}>
                  {t('common.retry')}
                </Button>
              ) : null}
            </div>
          ) : null}

          {/* Counts come from the already-fetched rows, so the status filter
              needs no extra request. Owner options come from the existing
              tenant-scoped process-instance owners endpoint. */}
          <SortDropdown
            options={STATUS_FILTER_OPTIONS.map((option) => ({
              value: option.value,
              label: t(option.labelKey),
              count: statusCounts[option.value as StatusFilter] ?? 0,
            }))}
            value={statusFilter}
            onChange={(value) => update({ status: value === 'all' ? null : value })}
            label={t('common.status')}
            className="min-w-0"
          />
          <SortDropdown
            label={t('processes.list.owner')}
            options={[
              { value: OWNER_FILTER_ALL_VALUE, label: t('processes.list.filterAll') },
              ...owners.map((owner) => ({ value: String(owner.id), label: owner.username })),
            ]}
            value={ownerFilter}
            onChange={(value) => onOwnerFilterChange?.(value)}
            className="min-w-0"
          />

          <SortDropdown
            options={SORT_OPTIONS.map((option) => ({
              value: option.value,
              label: t(option.labelKey),
            }))}
            value={sortDir}
            onChange={(value) => update({ sort: value === 'asc' ? value : null })}
            className="min-w-0"
          />

          {isFiltered && (
            <Button type="button" variant="ghost" size="sm" onClick={clear}>
              {t('common.clearFilters')}
            </Button>
          )}

          <div className="ml-auto whitespace-nowrap text-[13px] text-muted-foreground">
            {loading ? t('common.loading') : resultCount}
          </div>
        </div>

        {error ? (
          <p className="mb-4 text-sm text-destructive" role="alert">
            {error}
          </p>
        ) : null}

        {statusError ? (
          <p className="mb-4 text-sm text-destructive" role="alert">
            {statusError}
          </p>
        ) : null}

        <Card variant="bordered" className="min-h-80 min-w-0 flex-1">
          <ListScrollArea ready={!loading}>
            {loading ? (
              <div className="px-[22px] py-8 text-sm text-muted-foreground">{t('processes.list.loadingModels')}</div>
            ) : isEmpty ? (
              <EmptyState
                title={groupFilterOn ? t('processes.list.empty.groupTitle') : t('processes.list.empty.title')}
                description={
                  groupFilterOn
                    ? t('processes.list.empty.groupDescription', { total: totalForEmpty })
                    : search.trim()
                      ? t('processes.list.empty.searchDescription')
                      : t('processes.list.empty.description')
                }
                actions={
                  <>
                    {onCreateModel ? (
                      <Button type="button" variant="pill" size="pill" onClick={onCreateModel} className="text-xs">
                        {t('processes.newProcessModel')}
                      </Button>
                    ) : null}
                    {groupFilterOn ? (
                      <Button
                        type="button"
                        variant="pill-outline"
                        size="pill"
                        onClick={onClearGroupFilter}
                        className="text-xs"
                      >
                        {t('processes.list.empty.clearFilter')}
                      </Button>
                    ) : null}
                  </>
                }
              />
            ) : (
              <DataTable
                columns={columns}
                rows={pageRows}
                getRowKey={(model) => JSON.stringify([model.tenant_id, model.id])}
                onRowClick={(model) => onOpenModel?.(model)}
                minWidth={`${(showRunMetrics ? 1000 : 760) + (showTenant ? 156 : 0)}px`}
                className="overflow-visible"
              />
            )}
          </ListScrollArea>

          {!loading && !isEmpty ? (
            <div className="border-t border-border px-[22px] py-3.5">
              <Pagination
                page={page}
                onPageChange={setPage}
                totalItems={filtered.length}
                pageSize={perPage}
                pageSizeOptions={PAGE_SIZE_OPTIONS}
                onPageSizeChange={(value) => update({ perPage: value === DEFAULT_PAGE_SIZE ? null : String(value) })}
              />
            </div>
          ) : null}
        </Card>
      </div>

      <ConfirmDialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deleting) {
            setDeleteTarget(null);
            setDeleteError(null);
          }
        }}
        title={t('processes.list.deleteDialog.title')}
        description={
          deleteTarget ? (
            <>
              <Trans
                {...literalTransValues}
                i18nKey="processes.list.deleteDialog.description"
                values={{ name: deleteTarget.display_name }}
                components={{ strong: <span className="font-semibold text-foreground" /> }}
              />
              {deleteError ? (
                <span className="mt-2 block text-destructive" role="alert">
                  {deleteError}
                </span>
              ) : null}
            </>
          ) : null
        }
        confirmLabel={deleting ? t('processes.deleting') : t('common.delete')}
        tone="destructive"
        pending={deleting}
        onConfirm={confirmDelete}
      />
    </>
  );
}
