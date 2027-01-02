// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { type RefObject, useEffect, useRef } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';

/**
 * List pages keep search / filters / sort / page in the URL (refresh + shareable links), and
 * remember the last query and scroll offset per path in sessionStorage so a bare-path link
 * (sidebar, breadcrumb, navigate after submit) lands back on the same view.
 */
const PREFIX = 'm8flow_list_state:';

// Routes that opt into useListParams. Detail-page queries can carry navigation state.
export const LIST_QUERY_KEYS = {
  '/processes': ['search', 'status', 'sort', 'owner', 'group', 'groupTenantId', 'page', 'perPage'],
  '/process-instances': ['search', 'status', 'completed', 'startedBy', 'scope', 'sort', 'page', 'perPage'],
  '/task-review': ['page', 'perPage', 'sort', 'assignment'],
  '/templates': ['search', 'visibility', 'order', 'page', 'view'],
  '/dmn-library': ['search', 'status', 'order', 'page'],
  '/tenants': ['search', 'field', 'status', 'sort', 'dir'],
  '/tenant-management': ['tab', 'search', 'page'],
  '/connectors': ['search'],
  '/system/nats': ['tab', 'tenant', 'outcome', 'process', 'eventId', 'failures', 'source', 'page', 'perPage'],
} as const satisfies Record<string, readonly string[]>;

/** Rows-per-page choices shared by the paginated list tables. */
export const PAGE_SIZE_OPTIONS = [25, 50, 100];
export const DEFAULT_PAGE_SIZE = 25;

/** The `perPage` URL param when it is one of PAGE_SIZE_OPTIONS, else the default. */
export function readPageSize(params: URLSearchParams): number {
  const value = Number(params.get('perPage'));
  return PAGE_SIZE_OPTIONS.includes(value) ? value : DEFAULT_PAGE_SIZE;
}

export function tenantSwitchDestination(pathname: string, search: string): string {
  const path = pathname.replace(/\/+$/, '') || '/';
  const listPath = /^\/tenant-management\/[^/]+$/.test(path) ? '/tenant-management' : path;
  const keys = (LIST_QUERY_KEYS as Record<string, readonly string[]>)[listPath];
  if (!keys) return `${pathname}${search}`;
  const params = new URLSearchParams(search);
  for (const key of keys) params.delete(key);
  const query = params.toString();
  return `${pathname}${query ? `?${query}` : ''}`;
}

function read(key: string): string | null {
  try {
    return sessionStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    if (value) sessionStorage.setItem(PREFIX + key, value);
    else sessionStorage.removeItem(PREFIX + key);
  } catch {
    // Storage unavailable (private mode / blocked): the URL alone still carries the state.
  }
}

/**
 * Forget every remembered list view: on tenant switch, tenant finalization and logout. PREFIX is
 * the only key namespace list state has ever used, so this wipe is complete.
 */
export function clearListState(): void {
  try {
    // Accessing the storage object itself can throw when browser storage is blocked.
    const storage = sessionStorage;
    const keys: string[] = [];
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key?.startsWith(PREFIX)) keys.push(key);
    }
    for (const key of keys) storage.removeItem(key);
  } catch {
    // ignore
  }
}

/** Only declared keys belong to the list; kept keys survive Clear, and other URL state is untouched. */
export function useListParams({ keys, keep = [] }: { keys: readonly string[]; keep?: readonly string[] }) {
  const [params, setParams] = useSearchParams();
  const { pathname, search } = useLocation();

  // Restore once per arrival at a path, including a path change on a reused instance. A later
  // empty query on the same path is the user clearing the list, so it must not restore again.
  const arrivedAt = useRef<string | null>(null);
  useEffect(() => {
    if (arrivedAt.current === pathname) return;
    arrivedAt.current = pathname;
    if (search) return;
    const saved = read(`q:${pathname}`);
    if (saved) {
      const restored = new URLSearchParams();
      for (const [key, value] of new URLSearchParams(saved)) {
        if (keys.includes(key)) restored.append(key, value);
      }
      if (restored.size) setParams(restored, { replace: true });
    }
  }, [pathname, search, setParams, keys]);

  useEffect(() => {
    const remembered = new URLSearchParams();
    for (const [key, value] of new URLSearchParams(search)) {
      if (keys.includes(key)) remembered.append(key, value);
    }
    write(`q:${pathname}`, remembered.size ? `?${remembered}` : '');
  }, [pathname, search, keys]);

  function update(changes: Record<string, string | null | undefined>, { resetPage = true } = {}) {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const [key, value] of Object.entries(changes)) {
          if (!keys.includes(key)) continue;
          if (value) next.set(key, value);
          else next.delete(key);
        }
        if (resetPage && keys.includes('page') && !('page' in changes)) next.delete('page');
        return next;
      },
      { replace: true },
    );
  }

  /** Page navigation: only the page changes; page 1 is the default, so it leaves the URL. */
  function setPage(page: number) {
    update({ page: page > 1 ? String(page) : null }, { resetPage: false });
  }

  function clear() {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const key of keys) {
          if (!keep.includes(key)) next.delete(key);
        }
        return next;
      },
      { replace: true },
    );
  }

  const isFiltered = [...params.keys()].some((key) => keys.includes(key) && !keep.includes(key));

  return { params, update, setPage, clear, isFiltered };
}

/**
 * Saves the scroll offset for this exact list view (path + query) and restores it once `ready`.
 * Scrolls the window by default; list pages whose rows live in their own overflow container
 * (ListScrollArea) pass that element as `target`.
 */
export function useRestoreScroll(ready: boolean, target?: RefObject<HTMLElement | null>): void {
  const { pathname, search } = useLocation();
  const key = `y:${pathname}${search}`;
  const restoredAtKey = useRef<string | null>(null);

  useEffect(() => {
    if (!ready || restoredAtKey.current === key) return;
    const y = Number(read(key));
    if (y > 0) {
      const frame = requestAnimationFrame(() => {
        restoredAtKey.current = key;
        if (target) target.current?.scrollTo(0, y);
        else window.scrollTo(0, y);
      });
      // A query change or a new load must cancel a restore queued for the previous view.
      return () => cancelAnimationFrame(frame);
    }
    restoredAtKey.current = key;
  }, [ready, key, target]);

  useEffect(() => {
    const scroller = target ? target.current : window;
    if (!scroller) return;
    const offset = () => (target ? (target.current?.scrollTop ?? 0) : window.scrollY);
    // ponytail: writes on every scroll event; throttle if it ever shows up in a profile.
    const onScroll = () => write(key, String(Math.round(offset())));
    scroller.addEventListener('scroll', onScroll, { passive: true });
    return () => scroller.removeEventListener('scroll', onScroll);
  }, [key, target]);
}
