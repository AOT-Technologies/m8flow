// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { useBeforeUnload } from 'react-router-dom';

/** Asks before unsaved edits are lost: on a reload, and on a click on an in-app link.
 * `leaveTo` is the link waiting for an answer. */
export function useUnsavedChangesGuard(dirty: boolean) {
  const [leaveTo, setLeaveTo] = useState<string | null>(null);
  const allowLeave = useRef(false);
  useBeforeUnload(useCallback((event) => { if (dirty && !allowLeave.current) event.preventDefault(); }, [dirty]));
  useEffect(() => {
    if (!dirty) return undefined;
    function onClick(event: MouseEvent) {
      if (allowLeave.current || event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = (event.target as Element | null)?.closest('a[href]');
      if (!(anchor instanceof HTMLAnchorElement) || anchor.target === '_blank') return;
      const url = new URL(anchor.href, window.location.origin);
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      event.preventDefault();
      event.stopPropagation();
      setLeaveTo(`${url.pathname}${url.search}${url.hash}`);
    }
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, [dirty]);
  return { leaveTo, setLeaveTo, allowLeave };
}
