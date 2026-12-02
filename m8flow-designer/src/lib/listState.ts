import { useEffect, useRef } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';

/**
 * List pages keep search / filters / sort / page in the URL (refresh + shareable links), and
 * remember the last query and scroll offset per path in sessionStorage so a bare-path link
 * (sidebar, breadcrumb, navigate after submit) lands back on the same view.
 */
const PREFIX = 'm8flow_list_state:';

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

export function useListParams({ keep = [] }: { keep?: string[] } = {}) {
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
    if (saved) setParams(new URLSearchParams(saved), { replace: true });
  }, [pathname, search, setParams]);

  useEffect(() => {
    write(`q:${pathname}`, search);
  }, [pathname, search]);

  function update(changes: Record<string, string | null | undefined>, { resetPage = true } = {}) {
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const [key, value] of Object.entries(changes)) {
          if (value) next.set(key, value);
          else next.delete(key);
        }
        if (resetPage && !('page' in changes)) next.delete('page');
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
        const next = new URLSearchParams();
        for (const key of keep) {
          const value = current.get(key);
          if (value) next.set(key, value);
        }
        return next;
      },
      { replace: true },
    );
  }

  const isFiltered = [...params.keys()].some((key) => !keep.includes(key));

  return { params, update, setPage, clear, isFiltered };
}

/**
 * Saves the window scroll offset for this exact list view (path + query) and restores it once
 * `ready`. Every AppShell page scrolls the window (sticky sidebar, growing `<main>`), so the
 * window is the scroller here; a list living in its own overflow container must not use this.
 */
export function useRestoreScroll(ready: boolean): void {
  const { pathname, search } = useLocation();
  const key = `y:${pathname}${search}`;
  const restoredAtKey = useRef<string | null>(null);

  useEffect(() => {
    if (!ready || restoredAtKey.current === key) return;
    const y = Number(read(key));
    if (y > 0) {
      const frame = requestAnimationFrame(() => {
        restoredAtKey.current = key;
        window.scrollTo(0, y);
      });
      // A query change or a new load must cancel a restore queued for the previous view.
      return () => cancelAnimationFrame(frame);
    }
    restoredAtKey.current = key;
  }, [ready, key]);

  useEffect(() => {
    // ponytail: writes on every scroll event; throttle if it ever shows up in a profile.
    const onScroll = () => write(key, String(Math.round(window.scrollY)));
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, [key]);
}
