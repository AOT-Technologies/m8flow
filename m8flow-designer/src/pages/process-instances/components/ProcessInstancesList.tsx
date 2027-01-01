// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, type KeyboardEvent } from 'react';
import { Copy, ExternalLink, Link2 } from 'lucide-react';
import type { ParseKeys } from 'i18next';
import { useTranslation } from 'react-i18next';

import type { ProcessInstanceListItem, ProcessInstanceScope, ProcessInstanceSort } from '@/lib/processInstancesApi';
import { ActionMenu } from '@/components/library/action-menu/ActionMenu';
import { Alert } from '@/components/library/alert/Alert';
import { Chip } from '@/components/library/chip/Chip';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { ListScrollArea } from '@/components/library/list-scroll-area/ListScrollArea';
import { Pagination } from '@/components/library/pagination/Pagination';
import { Pill } from '@/components/library/pill/Pill';
import { processInstanceStatusToPillProps } from '@/components/library/pill/processInstanceStatusToPillProps';
import { SearchBar } from '@/components/library/search-bar/SearchBar';
import { SortDropdown, type SortDropdownOption } from '@/components/library/sort-dropdown/SortDropdown';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { formatDuration } from '@/pages/process-model-detail/components/ProcessModelOverview';
import { PAGE_SIZE_OPTIONS } from '@/lib/listState';
import { formatRelativeTime } from '@/lib/relativeTime';

export type ProcessInstancesListProps = {
  instances: ProcessInstanceListItem[];
  loading?: boolean;
  error?: string | null;
  search: string;
  onSearchChange: (value: string) => void;
  status: string;
  onStatusChange: (value: string) => void;
  /** `completed=today` filter (Home "Completed today" card); shown as a removable chip. */
  completedToday?: boolean;
  onClearCompletedToday?: () => void;
  owners: string[];
  startedBy: string;
  onStartedByChange: (value: string) => void;
  /** '' = the backend default: every instance for tenant-wide readers, "mine" otherwise. */
  scope?: ProcessInstanceScope | '';
  onScopeChange?: (value: ProcessInstanceScope | '') => void;
  /** Backend permission GET /process-instances: adds the "All instances" scope. */
  canReadAllInstances?: boolean;
  sort: ProcessInstanceSort;
  onSortChange: (value: ProcessInstanceSort) => void;
  page: number;
  perPage: number;
  onPerPageChange: (value: number) => void;
  totalCount: number;
  onPageChange: (page: number) => void;
  /** Resets search/filters/sort/page; omitted when the list is already at its defaults. */
  onClear?: () => void;
  onOpenInstance?: (instance: ProcessInstanceListItem) => void;
  /** All-Tenants super-admin view: adds a Tenant column so rows from
   * different tenants are distinguishable. */
  showTenant?: boolean;
};

/** No mockup exists for a standalone Process Instances page (it appears
 * only as the "Recent instances" table inside a process model's detail in
 * Processes.dc.html). This table mirrors that column shape plus the app's
 * other tabular lists (ProcessesModelsList.tsx) — instance rows are
 * report-style data (status/timing columns), not browsable content. */
const STATUS_OPTIONS: { value: string; labelKey: ParseKeys }[] = [
  { value: '', labelKey: 'processInstances.status.all' },
  // Backend pseudo-status: every live status (the Home "Active" card's set).
  { value: 'active', labelKey: 'processInstances.status.active' },
  { value: 'running', labelKey: 'processInstances.status.running' },
  { value: 'waiting', labelKey: 'processInstances.status.waiting' },
  { value: 'user_input_required', labelKey: 'processInstances.status.userInputRequired' },
  { value: 'suspended', labelKey: 'processInstances.status.suspended' },
  { value: 'complete', labelKey: 'common.instanceStatus.complete' },
  { value: 'error', labelKey: 'common.instanceStatus.error' },
  { value: 'terminated', labelKey: 'processInstances.status.terminated' },
  { value: 'cancelling', labelKey: 'processInstances.status.cancelling' },
  { value: 'cancelled', labelKey: 'processInstances.status.cancelled' },
  { value: 'not_started', labelKey: 'processInstances.status.notStarted' },
];

// Values must match the backend allowlist (workflow.py `_INSTANCE_SORTS`).
// Labels are bare (no "Sort: " prefix baked in) — `SortDropdown` supplies
// that prefix itself via its `label` prop ; the union type on onSortChange keeps the values honest.
const SORT_OPTIONS: { value: ProcessInstanceSort; labelKey: ParseKeys }[] = [
  { value: 'newest', labelKey: 'processInstances.list.sort.newest' },
  { value: 'oldest', labelKey: 'processInstances.list.sort.oldest' },
  { value: 'recent_start', labelKey: 'processInstances.list.sort.recentStart' },
  { value: 'status', labelKey: 'common.status' },
];

const SCOPE_OPTIONS: { value: ProcessInstanceScope; labelKey: ParseKeys }[] = [
  { value: 'mine', labelKey: 'processInstances.list.scope.mine' },
  { value: 'started', labelKey: 'processInstances.list.scope.started' },
  { value: 'assigned', labelKey: 'processInstances.list.scope.assigned' },
];

export function ProcessInstancesList({
  instances,
  loading = false,
  error = null,
  search,
  onSearchChange,
  status,
  onStatusChange,
  completedToday = false,
  onClearCompletedToday,
  owners,
  startedBy,
  onStartedByChange,
  scope = '',
  onScopeChange,
  canReadAllInstances = false,
  sort,
  onSortChange,
  page,
  perPage,
  onPerPageChange,
  totalCount,
  onPageChange,
  onClear,
  onOpenInstance,
  showTenant = false,
}: ProcessInstancesListProps) {
  const { t } = useTranslation();
  const searchRef = useRef<HTMLInputElement>(null);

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

  function onSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Escape') {
      onSearchChange('');
      searchRef.current?.blur();
    }
  }

  const resultCount = t('processInstances.list.resultCount', { count: totalCount });
  const isEmpty = !loading && !error && instances.length === 0;

  const statusOptions = STATUS_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) }));
  const sortOptions = SORT_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) }));
  // '' is the backend default, so it is "All instances" for tenant-wide readers and
  // "All my instances" for everyone else (who never see other users' instances).
  const scopeOptions: SortDropdownOption[] = canReadAllInstances
    ? [
        { value: '', label: t('processInstances.list.scope.all') },
        ...SCOPE_OPTIONS.map((option) => ({ value: option.value, label: t(option.labelKey) })),
      ]
    : SCOPE_OPTIONS.map((option) => ({ value: option.value === 'mine' ? '' : option.value, label: t(option.labelKey) }));
  const startedByOptions: SortDropdownOption[] = [
    { value: '', label: t('processInstances.status.all') },
    ...owners.map((owner) => ({ value: owner, label: owner })),
  ];

  const showBusinessKey = instances.some((i) => i.businessKey);
  // The Tenant and Business key columns need room, so they tighten the other columns and only show
  // Involvement when a row on this page has a Started/Assigned tag (an empty column would just
  // push the table past common screen widths). Without them the list keeps its original layout.
  const compact = showTenant || showBusinessKey;
  const showInvolvement = !compact || instances.some((i) => i.started_by_me || i.assigned_to_me);

  const columns: DataTableColumn<ProcessInstanceListItem>[] = [
    ...(showTenant
      ? [
          {
            key: 'tenant',
            header: t('processInstances.list.columns.tenant'),
            width: 'minmax(100px,1fr)',
            className: 'truncate text-[13px] text-muted-foreground',
            render: (instance: ProcessInstanceListItem) => (
              <TruncatedText text={instance.tenant_name || instance.tenant_id} />
            ),
          } as DataTableColumn<ProcessInstanceListItem>,
        ]
      : []),
    {
      key: 'id',
      header: t('processInstances.fields.id'),
      width: '64px',
      // Link-colored to signal the row is openable (Processes.dc.html
      // styles the instance id in link color); the whole row already
      // navigates via onRowClick, so this stays plain text.
      className: 'font-mono text-[13px] font-medium text-info',
      render: (instance) => instance.id,
    },
    {
      key: 'model',
      header: t('processInstances.list.columns.processModel'),
      width: compact ? 'minmax(160px,2fr)' : 'minmax(200px,2fr)',
      className: 'min-w-0 truncate text-[14px] font-medium text-foreground',
      render: (instance) => <TruncatedText text={instance.process_model_display_name} />,
    },
    ...(showBusinessKey
      ? [
          {
            key: 'businessKey',
            header: t('processInstances.fields.businessKey'),
            width: 'minmax(100px,1fr)',
            className: 'truncate font-mono text-[13px] text-muted-foreground',
            render: (instance: ProcessInstanceListItem) => <TruncatedText text={instance.businessKey} />,
          } as DataTableColumn<ProcessInstanceListItem>,
        ]
      : []),
    {
      key: 'status',
      header: t('common.status'),
      // Fits the English "User Input Required" pill; longer translations truncate (full label on hover).
      width: '160px',
      render: (instance) => <StatusPill status={instance.status} />,
    },
    {
      key: 'started',
      header: t('processInstances.fields.started'),
      width: compact ? '110px' : '120px',
      className: 'text-[13px] text-muted-foreground',
      render: (instance) => formatRelativeTime(instance.started_at),
    },
    {
      key: 'startedBy',
      header: t('processInstances.fields.startedBy'),
      width: compact ? 'minmax(110px,1fr)' : '130px',
      className: 'truncate text-[13px] text-muted-foreground',
      render: (instance) => <TruncatedText text={instance.started_by} />,
    },
    ...(showInvolvement
      ? [
          {
            key: 'involvement',
            header: t('processInstances.list.columns.involvement'),
            width: '150px',
            render: (instance: ProcessInstanceListItem) => (
              <div className="flex flex-wrap gap-1">
                {instance.started_by_me ? (
                  <Pill tone="info" dot={false}>
                    {t('processInstances.list.scope.started')}
                  </Pill>
                ) : null}
                {instance.assigned_to_me ? (
                  <Pill tone="muted" dot={false}>
                    {t('processInstances.list.scope.assigned')}
                  </Pill>
                ) : null}
              </div>
            ),
          } as DataTableColumn<ProcessInstanceListItem>,
        ]
      : []),
    {
      key: 'duration',
      header: t('processInstances.list.columns.duration'),
      width: compact ? '90px' : '100px',
      className: 'text-right font-mono text-[13px] text-muted-foreground',
      render: (instance) =>
        instance.started_at != null && instance.ended_at != null
          ? formatDuration(Math.max(0, (Date.parse(instance.ended_at) - Date.parse(instance.started_at)) / 1000))
          : '—',
    },
    {
      key: 'actions',
      header: <span className="sr-only">{t('common.actions')}</span>,
      width: '44px',
      render: (instance) => (
        <div
          className="flex items-center justify-end"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <RowActionsMenu instance={instance} onOpen={() => onOpenInstance?.(instance)} />
        </div>
      ),
    },
  ];

  return (
    <>
      <div className="mb-7 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-[32px] font-semibold tracking-tight text-foreground">{t('processInstances.title')}</h1>
        </div>
      </div>

      <div className="flex flex-1 flex-col">
        <div className="mb-[18px] flex flex-wrap items-center gap-2.5">
          <SearchBar
            ref={searchRef}
            type="search"
            value={search}
            onChange={onSearchChange}
            onKeyDown={onSearchKeyDown}
            placeholder={t('processInstances.list.searchPlaceholder')}
            aria-label={t('processInstances.list.searchLabel')}
            className="max-w-[420px] min-w-0 flex-1"
          />

          <SortDropdown
            label={t('common.status')}
            options={statusOptions}
            value={status}
            onChange={onStatusChange}
            className="min-w-0"
          />

          <SortDropdown
            label={t('processInstances.list.scope.label')}
            options={scopeOptions}
            value={scope === 'mine' && !canReadAllInstances ? '' : scope}
            onChange={(value) => onScopeChange?.(value as ProcessInstanceScope | '')}
            className="min-w-0"
          />

          {/* The backend returns no owners to own-instance readers. */}
          {owners.length > 0 && (
            <SortDropdown
              label={t('processInstances.fields.startedBy')}
              options={startedByOptions}
              value={startedBy}
              onChange={onStartedByChange}
              className="min-w-0"
            />
          )}

          <SortDropdown
            options={sortOptions}
            value={sort}
            onChange={(value) => onSortChange(value as ProcessInstanceSort)}
            className="min-w-0"
          />

          {completedToday && (
            <Chip
              removable
              onRemove={onClearCompletedToday}
              removeLabel={t('processInstances.list.clearCompletedToday')}
            >
              {t('home.stats.completedToday')}
            </Chip>
          )}

          {onClear && (
            <Button type="button" variant="ghost" size="sm" onClick={onClear}>
              {t('common.clearFilters')}
            </Button>
          )}

          <div className="ml-auto whitespace-nowrap text-[13px] text-muted-foreground">
            {loading ? t('common.loading') : resultCount}
          </div>
        </div>

        {error ? (
          <Alert tone="error" className="mb-4">
            {error}
          </Alert>
        ) : null}

        <Card variant="bordered" className="min-h-80 flex-1">
          <ListScrollArea ready={!loading}>
            {loading ? (
              <div className="px-[22px] py-8 text-sm text-muted-foreground">{t('processInstances.list.loading')}</div>
            ) : isEmpty ? (
              <div className="px-6 py-[52px] text-center">
                <div className="text-[15.5px] font-semibold text-foreground">{t('processInstances.list.emptyTitle')}</div>
                <p className="mt-2 text-[13.5px] text-muted-foreground">
                  {search.trim() || status || completedToday || startedBy || scope
                    ? t('processInstances.list.emptyFiltered')
                    : canReadAllInstances
                      ? t('processInstances.list.emptyNoRuns')
                      : t('processInstances.list.emptyMine')}
                </p>
              </div>
            ) : (
              <DataTable
                columns={columns}
                rows={instances}
                getRowKey={(instance) => instance.id}
                onRowClick={(instance) => onOpenInstance?.(instance)}
                minWidth="804px"
                className="overflow-visible"
              />
            )}
          </ListScrollArea>

          {!loading && !isEmpty ? (
            <div className="border-t border-border px-[22px] py-3.5">
              <Pagination
                page={page}
                onPageChange={onPageChange}
                totalItems={totalCount}
                pageSize={perPage}
                pageSizeOptions={PAGE_SIZE_OPTIONS}
                onPageSizeChange={onPerPageChange}
              />
            </div>
          ) : null}
        </Card>
      </div>
    </>
  );
}

/** Status pill that truncates inside its column instead of spilling into the next one. */
function StatusPill({ status }: { status: string }) {
  const { children: label, ...pillProps } = processInstanceStatusToPillProps(status);
  return (
    <Pill {...pillProps} className="max-w-full" title={label}>
      <span className="min-w-0 truncate">{label}</span>
    </Pill>
  );
}

/** Cell text that shows its full value on hover when the column truncates it. */
function TruncatedText({ text }: { text?: string | null }) {
  return text ? <span title={text}>{text}</span> : <>—</>;
}

/** Read-only per-row overflow menu (Processes.dc.html row kebab). Lifecycle
 * actions (suspend/resume/terminate/retry) are deliberately out of scope —
 * they'd require workflow-write endpoints that don't exist yet — so this
 * offers only safe, local actions. */
function RowActionsMenu({
  instance,
  onOpen,
}: {
  instance: ProcessInstanceListItem;
  onOpen: () => void;
}) {
  const { t } = useTranslation();

  async function copy(text: string) {
    try {
      await navigator.clipboard?.writeText(text);
    } catch {
      // Clipboard can reject (permissions/insecure context) — a copy action
      // silently failing is acceptable; nothing else depends on it.
    }
  }

  const instanceUrl =
    typeof window !== 'undefined'
      ? `${window.location.origin}/process-instances/${instance.id}`
      : `/process-instances/${instance.id}`;

  return (
    <ActionMenu
      triggerLabel={t('processInstances.list.rowActions.label')}
      items={[
        { label: t('processInstances.list.rowActions.open'), icon: <ExternalLink className="size-3.5" />, onSelect: onOpen },
        {
          label: t('processInstances.list.rowActions.copyId'),
          icon: <Copy className="size-3.5" />,
          onSelect: () => copy(String(instance.id)),
        },
        {
          label: t('processInstances.copyLink'),
          icon: <Link2 className="size-3.5" />,
          onSelect: () => copy(instanceUrl),
        },
      ]}
    />
  );
}
