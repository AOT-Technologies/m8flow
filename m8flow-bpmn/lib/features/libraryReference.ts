// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

/** A Business Rule Task's reference to a shared DMN: `library:<dmn>:<decision>@latest` or `...@3`.
 * The backend reads the same format (`catalog/dmn_references.py`). */
export type LibraryReference = {
  key: string;
  decisionId: string;
  /** `latest`, or a version number. */
  version: string;
  /** The reference without its version. */
  decision: string;
};

export function parseLibraryReference(value: unknown): LibraryReference | null {
  // A release's own BPMN says which version "latest" was: `@latest-4`.
  const match = typeof value === 'string'
    ? /^\s*(library:([a-z0-9-]+):([^\s:@<>]+))@(latest|\d+)(?:-\d+)?\s*$/.exec(value) : null;
  return match && { decision: match[1], key: match[2], decisionId: match[3], version: match[4] };
}

/** The version field asks with this event; the host answers with the DMN's latest published version number. */
export const LIBRARY_DMN_LATEST_REQUESTED = 'm8flow.library_dmn.latest_requested';
