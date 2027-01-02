// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from 'react-router-dom';
import { Download, Plus, Table2, Trash2 } from 'lucide-react';

import { ConfirmDialog } from '@/components/library/confirm-dialog/ConfirmDialog';
import { EmptyState } from '@/components/library/empty-state/EmptyState';
import { ListScrollArea } from '@/components/library/list-scroll-area/ListScrollArea';
import { Pagination } from '@/components/library/pagination/Pagination';
import { Pill } from '@/components/library/pill/Pill';
import { SearchBar } from '@/components/library/search-bar/SearchBar';
import { SortDropdown } from '@/components/library/sort-dropdown/SortDropdown';
import { useActiveTenant, useCapabilities, useTenantRegistry } from '@/components/session/hooks';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import {
  createDmn, deleteDmn, dmnErrorMessage, dmnPagePath, fetchDmn, fetchDmnLibrary, type DmnLibraryItem,
} from '@/lib/dmnLibraryApi';
import { downloadTextFile } from '@/lib/download';
import { LIST_QUERY_KEYS, useListParams } from '@/lib/listState';
import { formatRelativeTime } from '@/lib/relativeTime';

import { DmnDetailsDialog } from './DmnDetailsDialog';

const PER_PAGE = 12;
const MAX_DECISION_PILLS = 2;

const STATUS_FILTERS: Record<string, (row: DmnLibraryItem) => boolean> = {
  all: () => true,
  published: (row) => row.latest_version !== null,
  unpublished: (row) => row.latest_version !== null && row.has_unpublished_changes,
  'not-published': (row) => row.latest_version === null,
};

const decisionName = (decision: { id: string; name: string }) => decision.name || decision.id;

function matches(row: DmnLibraryItem, query: string): boolean {
  return [row.display_name, row.key, row.description, ...row.published_decisions.map(decisionName)]
    .some((text) => text.toLowerCase().includes(query));
}

export default function DmnLibraryPage() {
  const { scopedTenantId } = useActiveTenant();
  // Discard the previous tenant's DMNs at once when the selection changes.
  return <DmnLibraryGallery key={scopedTenantId} />;
}

/** Card gallery that follows the Templates page. The endpoint returns every DMN, so filters run here. */
function DmnLibraryGallery() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { scopedTenantId, isSuperAdmin, needsTenantForWrite } = useActiveTenant();
  const { canManageDmnLibrary } = useCapabilities();
  const { tenants } = useTenantRegistry();
  const { params, update, setPage, clear, isFiltered } = useListParams({ keys: LIST_QUERY_KEYS['/dmn-library'] });
  const searchRef = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<DmnLibraryItem[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<DmnLibraryItem | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchDmnLibrary(scopedTenantId)
      .then((result) => { if (!cancelled) setRows(result); })
      .catch((err: unknown) => { if (!cancelled) setLoadError(dmnErrorMessage(err, t('dmnLibrary.loadFailed'))); });
    return () => { cancelled = true; };
  }, [scopedTenantId, t]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        searchRef.current?.focus();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const search = params.get('search') ?? '';
  const statusParam = params.get('status') ?? '';
  const status = Object.keys(STATUS_FILTERS).includes(statusParam) ? statusParam : 'all';
  const oldestFirst = params.get('order') === 'asc';
  const query = search.trim().toLowerCase();
  const found = (rows ?? [])
    .filter((row) => STATUS_FILTERS[status](row) && matches(row, query))
    .sort((a, b) => (Date.parse(b.updated_at) - Date.parse(a.updated_at)) * (oldestFirst ? -1 : 1));
  const page = Math.min(Math.max(1, Number(params.get('page')) || 1), Math.max(1, Math.ceil(found.length / PER_PAGE)));

  // Under All tenants a key alone does not say whose DMN it is.
  const ownTenant = (row: DmnLibraryItem) => (isSuperAdmin ? row.tenant_id : null);

  async function attempt(action: () => Promise<void>) {
    setActionError(null);
    try {
      await action();
    } catch (err) {
      setActionError(dmnErrorMessage(err, t('dmnLibrary.failed')));
    }
  }

  return (
    <main className="flex h-screen min-w-0 flex-1 flex-col overflow-y-auto px-11 py-10">
      <div className="mb-7 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-[32px] font-semibold tracking-tight">{t('dmnLibrary.title')}</h1>
          <p className="mt-1 max-w-xl text-sm text-muted-foreground">{t('dmnLibrary.subtitle')}</p>
        </div>
        {canManageDmnLibrary && !needsTenantForWrite ? (
          <Button type="button" variant="pill-dark" size="pill" onClick={() => setCreating(true)}>
            <Plus className="size-3.5" aria-hidden />
            {t('dmnLibrary.new')}
          </Button>
        ) : null}
      </div>

      <div className="mb-[18px] flex flex-wrap items-center gap-2.5">
        <SearchBar
          ref={searchRef}
          type="search"
          value={search}
          onChange={(value) => update({ search: value })}
          placeholder={t('dmnLibrary.search')}
          aria-label={t('dmnLibrary.search')}
          className="max-w-[420px] min-w-0 flex-1"
        />
        <SortDropdown
          label={t('common.status')}
          options={[
            { value: 'all', label: t('tenants.statusFilter.all') },
            { value: 'published', label: t('common.modelStatus.published') },
            { value: 'unpublished', label: t('dmnLibrary.unpublished') },
            { value: 'not-published', label: t('dmnLibrary.notPublished') },
          ]}
          value={status}
          onChange={(value) => update({ status: value === 'all' ? null : value })}
          className="min-w-0"
        />
        <button
          type="button"
          onClick={() => update({ order: oldestFirst ? null : 'asc' })}
          className="inline-flex items-center gap-1.5 rounded-full border border-border bg-card px-3.5 py-2 text-[13px] font-medium text-foreground"
          aria-label={t(oldestFirst ? 'templates.gallery.sortAriaOldest' : 'templates.gallery.sortAriaNewest')}
        >
          {t('templates.gallery.sortUpdated', { arrow: oldestFirst ? '↑' : '↓' })}
        </button>
        {isFiltered ? (
          <Button type="button" variant="ghost" size="sm" onClick={clear}>{t('common.clearFilters')}</Button>
        ) : null}
        {rows ? (
          <div role="status" className="ml-auto text-[13px] whitespace-nowrap text-muted-foreground">
            {t('dmnLibrary.resultCount', { count: found.length })}
          </div>
        ) : null}
      </div>

      {loadError || actionError ? (
        <p className="mb-4 text-sm text-destructive" role="alert">{loadError ?? actionError}</p>
      ) : null}

      {/* As tall as its cards, so the page scrolls as it does on Templates. */}
      <ListScrollArea ready={rows !== null} className="shrink-0 basis-auto">
        {!rows && !loadError ? (
          <p role="status" className="py-8 text-sm text-muted-foreground">{t('dmnLibrary.loading')}</p>
        ) : null}
        {rows && !found.length ? (
          <EmptyState
            title={t(rows.length ? 'common.noData' : 'dmnLibrary.empty')}
            description={rows.length ? t('templates.gallery.emptyFiltered') : undefined}
          />
        ) : null}
        {found.length ? (
          <div className="grid grid-cols-1 gap-4 p-1 sm:grid-cols-2 xl:grid-cols-3">
            {found.slice((page - 1) * PER_PAGE, page * PER_PAGE).map((row) => (
              <DmnCard
                key={`${row.tenant_id}/${row.key}`}
                row={row}
                path={dmnPagePath(row.key, ownTenant(row))}
                tenantName={needsTenantForWrite
                  ? tenants.find((tenant) => tenant.id === row.tenant_id)?.name ?? row.tenant_id : null}
                onDownload={() => void attempt(async () => {
                  downloadTextFile(`${row.key}.dmn`, (await fetchDmn(row.key, ownTenant(row))).dmn_xml);
                })}
                onDelete={canManageDmnLibrary ? () => setDeleting(row) : undefined}
              />
            ))}
          </div>
        ) : null}
      </ListScrollArea>

      {found.length ? (
        <div className="mt-4">
          <Pagination page={page} onPageChange={setPage} totalItems={found.length} pageSize={PER_PAGE} />
        </div>
      ) : null}

      {creating ? (
        <DmnDetailsDialog
          onClose={() => setCreating(false)}
          onSubmit={async (details) => {
            const created = await createDmn(details, scopedTenantId);
            navigate(dmnPagePath(created.key, scopedTenantId));
          }}
        />
      ) : null}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title={t('dmnLibrary.deleteTitle', { name: deleting?.display_name ?? '' })}
        description={t('dmnLibrary.deleteDescription')}
        confirmLabel={t('common.delete')}
        onConfirm={() => void attempt(async () => {
          if (!deleting) return;
          // The server refuses, with its reason, while a process model uses the DMN.
          await deleteDmn(deleting.key, ownTenant(deleting));
          setRows((current) => current?.filter((row) => row !== deleting) ?? null);
        })}
      />
    </main>
  );
}

function DmnCard({ row, path, tenantName, onDownload, onDelete }: {
  row: DmnLibraryItem;
  path: string;
  tenantName: string | null;
  onDownload: () => void;
  /** Omitted without the manage permission. */
  onDelete?: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const iconButton = 'flex size-7 items-center justify-center rounded-full text-muted-foreground';

  return (
    // The whole card opens the DMN for the mouse; the Open link does it for the keyboard and new tabs.
    <Card variant="bordered" className="flex cursor-pointer flex-col gap-3 p-5" onClick={() => navigate(path)}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="line-clamp-1 text-[14.5px] font-semibold text-foreground">{row.display_name}</h2>
          <div className="mt-0.5 font-mono text-[11.5px] [overflow-wrap:anywhere] text-muted-foreground">
            {row.key}{row.latest_version ? ` · v${row.latest_version}` : ''}
          </div>
          {tenantName ? (
            <div className="mt-0.5 line-clamp-1 text-[12px] text-muted-foreground">
              {t('templates.card.tenant', { tenant: tenantName })}
            </div>
          ) : null}
        </div>
        <Pill tone={row.latest_version ? 'success' : 'muted'} dot={false} className="shrink-0">
          {t(row.latest_version ? 'common.modelStatus.published' : 'dmnLibrary.notPublished')}
        </Pill>
      </div>

      <p className={`line-clamp-2 text-[13px] text-muted-foreground ${row.description ? '' : 'italic'}`}>
        {row.description || t('templates.card.noDescription')}
      </p>

      <div className="flex flex-wrap items-center gap-1.5">
        {row.latest_version && row.has_unpublished_changes
          ? <Pill tone="warning" dot={false}>{t('dmnLibrary.unpublished')}</Pill> : null}
        {row.published_decisions.slice(0, MAX_DECISION_PILLS).map((decision) => (
          <Pill key={decision.id} dot={false}>{decisionName(decision)}</Pill>
        ))}
      </div>

      <div className="mt-auto flex items-center justify-between gap-2 border-t border-border pt-3 text-[12px] text-muted-foreground">
        {row.latest_version ? (
          <span className="flex items-center gap-1.5">
            <Table2 className="size-3.5" strokeWidth={1.8} aria-hidden />
            {t('dmnLibrary.decisionCount', { count: row.published_decisions.length })}
          </span>
        ) : null}
        <span className="ml-auto">{t('dmnLibrary.updated', { time: formatRelativeTime(row.updated_at) })}</span>
      </div>

      <div className="flex items-center gap-2" onClick={(event) => event.stopPropagation()}>
        <Button asChild variant="pill-outline" size="pill" className="px-3.5 py-1.5 text-[11.5px]">
          <Link to={path} aria-label={`${t('templates.card.open')} ${row.display_name}`}>{t('templates.card.open')}</Link>
        </Button>
        <span className="ml-auto flex items-center gap-1">
          <button
            type="button" onClick={onDownload} title={t('modeler.toolbar.download')}
            aria-label={`${t('modeler.toolbar.download')} ${row.display_name}`}
            className={`${iconButton} hover:bg-muted hover:text-foreground`}
          >
            <Download className="size-3.5" strokeWidth={1.8} aria-hidden />
          </button>
          {onDelete ? (
            <button
              type="button" onClick={onDelete} title={t('common.delete')}
              aria-label={`${t('common.delete')} ${row.display_name}`}
              className={`${iconButton} hover:bg-destructive/10 hover:text-destructive`}
            >
              <Trash2 className="size-3.5" strokeWidth={1.8} aria-hidden />
            </button>
          ) : null}
        </span>
      </div>
    </Card>
  );
}
