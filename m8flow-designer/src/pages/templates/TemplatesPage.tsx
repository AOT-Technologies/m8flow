// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import {
  deleteTemplate,
  exportTemplate,
  fetchTemplates,
  restoreTemplate,
  templateErrorMessage,
  type Template,
  type TemplatePagination,
} from '@/lib/templatesApi';
import i18n from '@/i18n';
import { downloadBlob } from '@/lib/download';
import { LIST_QUERY_KEYS, useListParams, useRestoreScroll } from '@/lib/listState';
import { getCurrentUser } from '@/lib/auth';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { CreateProcessModelFromTemplateDialog } from './components/CreateProcessModelFromTemplateDialog';
import { ImportTemplateDialog } from './components/ImportTemplateDialog';
import {
  TemplateDeleteConfirmDialog,
  TemplateRestoreConfirmDialog,
} from './components/TemplateGalleryConfirmDialogs';
import { TemplatesGalleryList, type VisibilityFilter } from './components/TemplatesGalleryList';
import type { TemplateGalleryMode } from './components/templateGalleryPermissions';

const PER_PAGE = 12;
/** Matches ProcessesModelsList's own ⌘K-search debounce intent — avoids
 * firing a server request per keystroke (this list is server-paginated/
 * -searched, unlike Processes' client-side filter, so debouncing here is
 * load-bearing, not just cosmetic). */
const SEARCH_DEBOUNCE_MS = 300;

/**
 * Templates gallery — wired to GET /m8flow/templates. Same tenant-gating
 * posture as ProcessesPage: super-admin must pick a concrete tenant, no
 * merged all-tenant catalog view, even though the backend itself would
 * technically allow one for an unscoped super-admin request — kept
 * consistent with this app's own established tenant-isolation convention
 * rather than relying on that backend leniency.
 */
export default function TemplatesPage() {
  const { activeTenantId, scopedTenantId, isSuperAdmin, needsTenantForWrite } = useActiveTenant();
  const {
    canAccessTenantManagement,
    canImportTemplates,
    canUpdateTemplates,
    canDeleteTemplates,
    canRestoreTemplates,
    canCreateProcessModelsFromTemplates,
  } = useCapabilities();
  const navigate = useNavigate();
  const actor = {
    canManageTemplates: canUpdateTemplates && !isSuperAdmin,
    canImportTemplates: canImportTemplates && !isSuperAdmin,
    canDeleteTemplates: canDeleteTemplates && !isSuperAdmin,
    canRestoreTemplates: canRestoreTemplates && !isSuperAdmin,
    isSuperAdmin,
    canManageTenant: Boolean(canAccessTenantManagement) && !isSuperAdmin,
    currentUsername: getCurrentUser()?.username ?? null,
    activeTenantId,
  };

  const { params, update, setPage, clear, isFiltered } = useListParams({ keys: LIST_QUERY_KEYS['/templates'] });
  const search = params.get('search') ?? '';
  const visibilityParam = params.get('visibility');
  const visibility: VisibilityFilter =
    visibilityParam === 'PRIVATE' || visibilityParam === 'TENANT' || visibilityParam === 'PUBLIC'
      ? visibilityParam
      : 'ALL';
  const order = params.get('order') === 'asc' ? 'asc' : 'desc';
  const page = Math.max(1, Number(params.get('page')) || 1);
  const galleryMode: TemplateGalleryMode = params.get('view') === 'deleted' ? 'deleted' : 'active';

  const [templates, setTemplates] = useState<Template[]>([]);
  const [pagination, setPagination] = useState<TemplatePagination | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Bumped after a successful delete/import to trigger a refetch — a
  // dependency, not a direct re-call, since the main fetch effect below
  // already owns loading/error state for the current filter combination.
  const [reloadKey, setReloadKey] = useState(0);
  // Errors from create/import/export/delete actions are
  // reported separately from the list's own load `error` above, so a
  // failed delete doesn't get mistaken for "the list failed to load."
  const [actionError, setActionError] = useState<string | null>(null);
  const [useTemplateTarget, setUseTemplateTarget] = useState<Template | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Template | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<Template | null>(null);
  const [actionBusy, setActionBusy] = useState(false);

  // Only a search edit waits for the debounce; paging and filters fetch straight away.
  const lastSearch = useRef(search);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const delay = search === lastSearch.current ? 0 : SEARCH_DEBOUNCE_MS;
    lastSearch.current = search;

    const timer = setTimeout(() => fetchTemplates({
      search: search || undefined,
      visibility: visibility === 'ALL' ? undefined : visibility,
      sortBy: 'created',
      order,
      page,
      perPage: PER_PAGE,
      tenantId: scopedTenantId ?? undefined,
      latestOnly: galleryMode === 'deleted' ? false : undefined,
      deletedOnly: galleryMode === 'deleted' ? true : undefined,
      includeDeleted: galleryMode === 'deleted' ? true : undefined,
    })
      .then(({ results, pagination: pg }) => {
        if (!cancelled) {
          setTemplates(results);
          setPagination(pg);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(templateErrorMessage(err, i18n.t('templates.errors.loadTemplates')));
          setTemplates([]);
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
  }, [scopedTenantId, search, visibility, order, page, reloadKey, galleryMode]);

  useRestoreScroll(!loading);

  const handleExport = useCallback(async (template: Template) => {
    setActionError(null);
    try {
      const blob = await exportTemplate(template.id);
      downloadBlob(`${template.templateKey}-v${template.version}.zip`, blob);
    } catch (err) {
      setActionError(templateErrorMessage(err, i18n.t('templates.errors.exportTemplate')));
    }
  }, []);

  const handleDelete = useCallback((template: Template) => {
    setActionError(null);
    setDeleteTarget(template);
  }, []);

  const handleRestore = useCallback((template: Template) => {
    setActionError(null);
    setRestoreTarget(template);
  }, []);

  async function confirmDelete() {
    if (!deleteTarget) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await deleteTemplate(deleteTarget.id);
      setDeleteTarget(null);
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(templateErrorMessage(err, i18n.t('templates.errors.deleteTemplate')));
    } finally {
      setActionBusy(false);
    }
  }

  async function confirmRestore() {
    if (!restoreTarget) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await restoreTemplate(restoreTarget.id);
      setRestoreTarget(null);
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(templateErrorMessage(err, i18n.t('templates.errors.restoreTemplate')));
    } finally {
      setActionBusy(false);
    }
  }

  return (
    <main className="flex-1 px-11 py-10">
      {actionError ? (
        <p className="mb-4 text-sm text-destructive" role="alert">
          {actionError}
        </p>
      ) : null}
      <TemplatesGalleryList
        templates={templates}
        loading={loading}
        error={error}
        search={search}
        onSearchChange={(value) => update({ search: value })}
        visibility={visibility}
        onVisibilityChange={(value) => update({ visibility: value === 'ALL' ? null : value })}
        order={order}
        onToggleOrder={() => update({ order: order === 'desc' ? 'asc' : null })}
        page={page}
        pageSize={PER_PAGE}
        totalCount={pagination?.total ?? templates.length}
        onPageChange={setPage}
        onClear={isFiltered ? clear : undefined}
        onOpenTemplate={(template) => navigate(`/templates/${template.id}`)}
        onUseTemplate={setUseTemplateTarget}
        onExportTemplate={handleExport}
        onDeleteTemplate={handleDelete}
        onRestoreTemplate={handleRestore}
        onImportClick={actor.canImportTemplates ? () => setImportOpen(true) : undefined}
        galleryMode={galleryMode}
        onGalleryModeChange={(mode) => update({ view: mode === 'deleted' ? mode : null })}
        actor={actor}
        isSuperAdmin={isSuperAdmin}
        canUseTemplate={canCreateProcessModelsFromTemplates && !needsTenantForWrite}
      />

      <TemplateDeleteConfirmDialog
        open={Boolean(deleteTarget)}
        templateName={deleteTarget?.name ?? ''}
        isPublished={Boolean(deleteTarget?.isPublished)}
        submitting={actionBusy}
        onCancel={() => { if (!actionBusy) setDeleteTarget(null); }}
        onConfirm={() => void confirmDelete()}
      />

      <TemplateRestoreConfirmDialog
        open={Boolean(restoreTarget)}
        templateName={restoreTarget?.name ?? ''}
        submitting={actionBusy}
        onCancel={() => { if (!actionBusy) setRestoreTarget(null); }}
        onConfirm={() => void confirmRestore()}
      />

      {useTemplateTarget ? (
        <CreateProcessModelFromTemplateDialog
          template={useTemplateTarget}
          open
          onClose={() => setUseTemplateTarget(null)}
          scopedTenantId={scopedTenantId}
          needsTenant={needsTenantForWrite}
          onCreated={(encodedProcessModelId) => {
            setUseTemplateTarget(null);
            navigate(`/processes/${encodedProcessModelId}`);
          }}
        />
      ) : null}

      <ImportTemplateDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={(templateId) => {
          setImportOpen(false);
          navigate(`/templates/${templateId}`);
        }}
      />
    </main>
  );
}
