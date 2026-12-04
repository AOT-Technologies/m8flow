// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import {
  fetchProcessInstanceOwners,
  fetchProcessInstances,
  type ProcessInstanceListItem,
  type ProcessInstancePagination,
  type ProcessInstanceScope,
  type ProcessInstanceSort,
} from '@/lib/processInstancesApi';
import i18n from '@/i18n';
import { LIST_QUERY_KEYS, useListParams, useRestoreScroll } from '@/lib/listState';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { PROCESS_INSTANCE_PAGE_SIZES, ProcessInstancesList } from './components/ProcessInstancesList';

const PER_PAGE_DEFAULT = 25;
/** The search box writes the URL per keystroke; debouncing the fetch avoids a request per key. */
const SEARCH_DEBOUNCE_MS = 300;

/**
 * Process Instances list — wired to GET /m8flow/process-instances.
 * Same tenant-gating posture as
 * Processes/Templates: super-admin must pick a concrete tenant, no merged
 * all-tenant catalog view.
 *
 * Every list control lives in the URL (`useListParams`), so refresh, shared links and
 * returning from an instance keep the view. `?search=` also lets
 * `ProcessModelOverview`'s "View all N" link land here pre-filtered.
 */
export default function ProcessInstancesPage() {
  const { scopedTenantId, isSuperAdmin } = useActiveTenant();
  // Tenant-wide readers see every instance unless they pick a scope; everyone
  // else sees instances they started or have a task in.
  const { canReadAllProcessInstances } = useCapabilities();
  // All Tenants (super-admin, no concrete tenant) renders the merged
  // cross-tenant list instead of a "choose a tenant" gate.
  const allTenants = isSuperAdmin && !scopedTenantId;
  const navigate = useNavigate();
  const { params, update, setPage, clear, isFiltered } = useListParams({ keys: LIST_QUERY_KEYS['/process-instances'] });
  const status = params.get('status') ?? '';
  const completedToday = params.get('completed') === 'today';
  const search = params.get('search') ?? '';
  const startedBy = params.get('startedBy') ?? '';
  const scopeParam = params.get('scope');
  const scope: ProcessInstanceScope | '' =
    scopeParam === 'mine' || scopeParam === 'started' || scopeParam === 'assigned' ? scopeParam : '';
  const sortParam = params.get('sort');
  const sort: ProcessInstanceSort =
    sortParam === 'oldest' || sortParam === 'recent_start' || sortParam === 'status' ? sortParam : 'newest';
  const perPageParam = Number(params.get('perPage'));
  const perPage = PROCESS_INSTANCE_PAGE_SIZES.includes(perPageParam) ? perPageParam : PER_PAGE_DEFAULT;
  const page = Math.max(1, Number(params.get('page')) || 1);
  // "Completed today" only narrows completed instances; any other status would always be empty.
  const onStatusChange = (value: string) =>
    update(value === 'complete' ? { status: value } : { status: value, completed: null });

  const [instances, setInstances] = useState<ProcessInstanceListItem[]>([]);
  const [pagination, setPagination] = useState<ProcessInstancePagination | null>(null);
  const [owners, setOwners] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Only a search edit waits for the debounce; paging and filters fetch straight away.
  const lastSearch = useRef(search);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const delay = search === lastSearch.current ? 0 : SEARCH_DEBOUNCE_MS;
    lastSearch.current = search;

    const timer = setTimeout(() => fetchProcessInstances({
      status: status || undefined,
      completed: completedToday ? 'today' : undefined,
      search: search || undefined,
      startedBy: startedBy || undefined,
      scope: scope || undefined,
      sort,
      page,
      perPage,
      tenantId: scopedTenantId ?? undefined,
    })
      .then(({ results, pagination: pg }) => {
        if (!cancelled) {
          setInstances(results);
          setPagination(pg);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : i18n.t('processInstances.list.loadError'));
          setInstances([]);
          setPagination(null);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      }), delay);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [scopedTenantId, search, status, completedToday, startedBy, scope, sort, page, perPage]);

  // Owner dropdown options — reloaded only when the tenant scope changes, not
  // on every filter/page change (the option set is tenant-wide, independent of
  // the current filters). Failures leave the dropdown at "All owners" only.
  useEffect(() => {
    let cancelled = false;
    fetchProcessInstanceOwners(scopedTenantId ?? undefined)
      .then((list) => {
        if (!cancelled) setOwners(list);
      })
      .catch(() => {
        if (!cancelled) setOwners([]);
      });
    return () => {
      cancelled = true;
    };
  }, [scopedTenantId]);

  useRestoreScroll(!loading);

  return (
    <main className="min-w-0 flex-1 px-11 py-10">
      <ProcessInstancesList
        instances={instances}
        loading={loading}
        error={error}
        search={search}
        onSearchChange={(value) => update({ search: value })}
        status={status}
        onStatusChange={onStatusChange}
        completedToday={completedToday}
        onClearCompletedToday={() => update({ completed: null })}
        owners={owners}
        startedBy={startedBy}
        onStartedByChange={(value) => update({ startedBy: value })}
        scope={scope}
        onScopeChange={(value) => update({ scope: value })}
        canReadAllInstances={canReadAllProcessInstances}
        sort={sort}
        onSortChange={(value) => update({ sort: value === 'newest' ? null : value })}
        page={page}
        perPage={perPage}
        onPerPageChange={(value) => update({ perPage: value === PER_PAGE_DEFAULT ? null : String(value) })}
        totalCount={pagination?.total ?? instances.length}
        onPageChange={setPage}
        onClear={isFiltered ? clear : undefined}
        showTenant={allTenants}
        onOpenInstance={(instance) => navigate(`/process-instances/${instance.id}`)}
      />
    </main>
  );
}
