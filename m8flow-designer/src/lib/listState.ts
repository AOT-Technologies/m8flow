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

/** Forget every remembered list view, e.g. when the active tenant changes. */
export function clearListState(): void {
  try {
    const keys = Object.keys(sessionStorage).filter((key) => key.startsWith(PREFIX));
    for (const key of keys) sessionStorage.removeItem(key);
  } catch {
    // ignore
  }
}

export function useListParams({ keep = [] }: { keep?: string[] } = {}) {
  const [params, setParams] = useSearchParams();
  const { pathname, search } = useLocation();

  useEffect(() => {
    if (search) return;
    const saved = read(`q:${pathname}`);
    if (saved) setParams(new URLSearchParams(saved), { replace: true });
    // Deliberately empty deps — arrival only. Re-running on `search` would undo Clear (an empty
    // query is the user resetting the list). No eslint-disable: react-hooks isn't configured here.
  }, []);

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

  return { params, update, clear, isFiltered };
}

/**
 * Saves the window scroll offset for this exact list view (path + query) and restores it once
 * `ready`. Every AppShell page scrolls the window (sticky sidebar, growing `<main>`), so the
 * window is the scroller here; a list living in its own overflow container must not use this.
 */
export function useRestoreScroll(ready: boolean): void {
  const { pathname, search } = useLocation();
  const key = `y:${pathname}${search}`;
  const restored = useRef(false);

  useEffect(() => {
    if (!ready || restored.current) return;
    restored.current = true;
    const y = Number(read(key));
    if (y > 0) requestAnimationFrame(() => window.scrollTo(0, y));
  }, [ready, key]);

  useEffect(() => {
    // ponytail: writes on every scroll event; throttle if it ever shows up in a profile.
    const onScroll = () => write(key, String(Math.round(window.scrollY)));
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, [key]);
}
