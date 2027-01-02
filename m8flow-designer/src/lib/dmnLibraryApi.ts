// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { apiFetch, apiGet, ApiError } from './api';

export type DmnLibraryItem = {
  key: string;
  tenant_id: string;
  display_name: string;
  description: string;
  latest_version: number | null;
  /** Decisions of the latest published version: what a Business Rule Task can call. */
  published_decisions: { id: string; name: string }[];
  has_unpublished_changes: boolean;
  working_revision: string;
  updated_at: string;
};

export type DmnLibraryUsage = {
  process_model_id: string;
  display_name: string;
  /** Version numbers, or `latest`. */
  draft_versions: string[];
  published_versions: number[];
};

export type DmnLibraryDetail = DmnLibraryItem & {
  dmn_xml: string;
  versions: { version: number; published_at: string | null; published_by: string | null }[];
  /** Only `fetchDmn` returns it: the server skips this slow lookup on writes. */
  used_by?: DmnLibraryUsage[];
};

const PATH = '/m8flow/dmn-library';

function url(path: string, tenantId?: string | null): string {
  return `${PATH}${path}${tenantId ? `?tenantId=${encodeURIComponent(tenantId)}` : ''}`;
}

async function write<T>(
  method: string, path: string, tenantId?: string | null, revision?: string, body?: unknown,
): Promise<T> {
  const response = await apiFetch(url(path, tenantId), {
    method,
    headers: {
      Accept: 'application/json',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...(revision ? { 'If-Match': `"${revision}"` } : {}),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return response.json() as Promise<T>;
}

const item = (key: string) => `/${encodeURIComponent(key)}`;

export const fetchDmnLibrary = (tenantId?: string | null) => apiGet<DmnLibraryItem[]>(url('', tenantId));

export const fetchDmn = (key: string, tenantId?: string | null) => apiGet<DmnLibraryDetail>(url(item(key), tenantId));

export const fetchDmnVersion = (key: string, version: number, tenantId?: string | null) =>
  apiGet<{ version: number; dmn_xml: string }>(url(`${item(key)}/versions/${version}`, tenantId));

export const createDmn = (
  input: { key: string; display_name: string; description: string; dmn_xml?: string }, tenantId?: string | null,
) => write<DmnLibraryDetail>('POST', '', tenantId, undefined, input);

export const updateDmn = (
  entry: DmnLibraryItem,
  changes: Partial<{ display_name: string; description: string; dmn_xml: string }>,
  tenantId?: string | null,
) => write<DmnLibraryDetail>('PUT', item(entry.key), tenantId, entry.working_revision, changes);

export const publishDmn = (entry: DmnLibraryItem, tenantId?: string | null) =>
  write<DmnLibraryDetail>('POST', `${item(entry.key)}/publish`, tenantId, entry.working_revision);

export const restoreDmn = (entry: DmnLibraryItem, version: number, tenantId?: string | null) =>
  write<DmnLibraryDetail>('POST', `${item(entry.key)}/restore`, tenantId, entry.working_revision, { version });

export const deleteDmn = (key: string, tenantId?: string | null) =>
  write<{ ok: boolean }>('DELETE', item(key), tenantId);

export function dmnPagePath(key: string, tenantId?: string | null): string {
  return `/dmn-library/${encodeURIComponent(key)}${tenantId ? `?tenantId=${encodeURIComponent(tenantId)}` : ''}`;
}

/** The server's own explanation when it sent one. */
export function dmnErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.serverMessage || fallback;
  return error instanceof Error && error.message ? error.message : fallback;
}

/** Publishing does something: the draft changed, or "latest" means a newer library version. */
export function canPublishAgain(
  model: { has_unpublished_changes?: boolean; library_update_available?: boolean },
): boolean {
  return Boolean(model.has_unpublished_changes || model.library_update_available);
}
