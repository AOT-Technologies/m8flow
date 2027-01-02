// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import {
  Link,
  useBeforeUnload,
  useNavigate,
  useParams,
  useSearchParams,
} from 'react-router-dom';
import { useTranslation } from 'react-i18next';

import i18n from '@/i18n';
import { Alert } from '@/components/library/alert/Alert';
import {
  ApiError,
  createProcessModelFile,
  deleteProcessModelFile,
  fetchConnectorsGrouped,
  fetchProcessModelDetail,
  fetchProcessModelFileContent,
  fetchProcessModelWorkingFile,
  fetchProcessModels,
  publishProcessModel,
  saveProcessModelFileContent,
  updateProcessModel,
  runScriptUnitTest,
  type ProcessModelDetailFile,
  type ProcessModelIdentity,
  type ProcessModelStatus,
  type ProcessModelTimerStartSchedule,
  type ProcessModelVersionState,
} from '@/lib/api';
import {
  normalizeProcessModelStatus,
  processModelStatusHint,
} from '@/components/library/pill/processModelStatusToPillProps';
import { startErrorMessage } from '@/lib/startProcessError';
import { NetworkError } from '@/lib/networkErrors';
import { useProcessStart } from '@/components/useProcessStart';
import { Breadcrumbs, type BreadcrumbLinkProps } from '@/components/library/breadcrumbs/Breadcrumbs';
import { DiagramCanvas } from './components/DiagramCanvas';
import type { DiagramCanvasHandle } from './components/DiagramCanvasHandle';
import type { CallActivitySearchProcessModel } from './components/CallActivitySearchDialog';
import { flattenConnectorGroupsToOperators } from './serviceTaskOperators';
import { fetchConnectorProfilesForPicker } from '@/lib/connectorsApi';
import { DeleteFileDialog, UnsavedChangesDialog } from './components/ModelerFileDialogs';
import { NotPrimaryBanner } from './components/ModelerBanners';
import { ModelerFileToolbar, type ModelerSavePhase } from './components/ModelerFileToolbar';
import { AddProcessModelFileDialog, fileOpensInModeler } from '@/pages/process-model-detail/components/AddProcessModelFileDialog';
import { ProcessModelVersionHistory } from '@/pages/process-model-detail/components/ProcessModelVersionHistory';
import { ProcessModelVersionStatus } from '@/pages/process-model-detail/components/ProcessModelVersionStatus';
import { useProcessModelVersionPermissions } from '@/pages/process-model-detail/components/useProcessModelVersionPermissions';
import { canPublishAgain, dmnPagePath, fetchDmnLibrary, type DmnLibraryItem } from '@/lib/dmnLibraryApi';
import { downloadTextFile } from '@/lib/download';
import { encodeProcessModelId } from '@/lib/processModelId';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { parseCallActivityProcessIo, type CallActivityProcessIo } from './callActivityProcessIo';

// Lazy, and only mounted while open: the dialog pulls Monaco, which must
// not land in the chunk that opening a .bpmn file loads (same reasoning as
// DiagramCanvas's lazy canvases).
const XmlEditorDialog = lazy(() =>
  import('./components/XmlEditorDialog').then((module) => ({ default: module.XmlEditorDialog })),
);

/** Save/dirty state machine (decided on the manual save design, HITL): the
 * Save button and the SavedStatusPill are never shown together — 'dirty'
 * shows the button, everything else shows the pill. 'error' is a brief
 * flash before automatically reverting to 'dirty' (the save didn't
 * actually succeed, so the diagram is still unsaved) rather than a
 * persistent state. */
type SavePhase = ModelerSavePhase;

const ERROR_FLASH_MS = 2500;

/** Adapter passed to `Breadcrumbs`' `LinkComponent` for client-side
 * navigation. */
function RouterBreadcrumbLink({ href, className, children }: BreadcrumbLinkProps) {
  return (
    <Link to={href} className={className}>
      {children}
    </Link>
  );
}

/**
 * Process Modeler — one file inside a process model per URL.
 * Fetches GET /m8flow/process-models/{id}/files/{fileName} and mounts
 * BpmnCanvas (.bpmn), DmnCanvas (.dmn), or TextFileCanvas (.json / .md).
 * Manual save (Cmd/Ctrl+S or the Save button) PUTs the current contents
 * back; the RBAC gap logged on the backend endpoint review (a.bpmn save
 * needs m8flow-core's V1 "admin" role, not just the editor group) is
 * deliberately not special-cased here — it surfaces as the same generic
 * "Save failed" flash as any other error (decided, not an oversight).
 */
export default function ProcessModelModelerPage() {
  const { processModelId, fileName } = useParams<{
    processModelId: string;
    fileName: string;
  }>();
  const { t } = useTranslation();
  const { start, picker } = useProcessStart();
  const navigate = useNavigate();
  const { scopedTenantId, needsTenantForWrite } = useActiveTenant();
  const [searchParams] = useSearchParams();
  // Navigation into the modeler always carries the model's own tenant under
  // All Tenants (model ids collide across tenants), so editing works once
  // arrived from a row; saving without any tenant stays disabled below.
  const tenantId = searchParams.get('tenantId') || scopedTenantId;
  const {
    canManageProcessModels,
    canStartProcesses,
    canCreateProcessModelFiles,
    canUpdateProcessModelFiles,
    canDeleteProcessModelFiles,
    decisionRegistryEnabled,
    canReadDmnLibrary,
  } = useCapabilities();
  // super-admin may edit catalog files when a concrete tenant is selected.
  /** Tenant the backend resolved this model to, for All-Tenants navigation
   * that arrived without an explicit ?tenantId. */
  const [resolvedTenantId, setResolvedTenantId] = useState<string | null>(null);
  const effectiveTenantId = tenantId || resolvedTenantId;
  // A regular user has no sidebar scope (their tenant is the cookie), so only
  // an All-Tenants super-admin with no resolved tenant is blocked from saving.
  const needsTenantToWrite = needsTenantForWrite && !effectiveTenantId;
  // Starting process instances and editing the process definition are
  // separate backend capabilities. Viewers may start published processes,
  // but must still receive the read-only modeler surface.
  const canManageCatalog = Boolean(canUpdateProcessModelFiles) && !needsTenantToWrite;
  const canCreateModelFile = canCreateProcessModelFiles && !needsTenantToWrite;
  const canDeleteModelFile = canDeleteProcessModelFiles && !needsTenantToWrite;
  const canSetPrimary = canManageProcessModels && !needsTenantToWrite;
  const modifiedId = processModelId ?? '';
  const file = fileName ?? '';
  const canvasRef = useRef<DiagramCanvasHandle>(null);

  const [xml, setXml] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(modifiedId) && Boolean(file));
  const [notFound, setNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savePhase, setSavePhase] = useState<SavePhase>('saved');
  // Breadcrumb group label (header layout, HITL): `fetchProcessModelDetail`
  // is the same detail call ProcessModelOverview already uses — reused here
  // rather than `fetchProcessGroups`'s list-and-find, since the model's own
  // detail response already carries its group's id/display name directly.
  // Falls back to the raw group id (the first `:`-segment of `modifiedId`)
  // until the fetch resolves, or forever if it fails — a label-only lookup
  // isn't worth a visible error state.
  const [groupInfo, setGroupInfo] = useState<{ id: string; displayName: string } | null>(null);
  // Same detail fetch also names this model's own breadcrumb crumb.
  const [modelDisplayName, setModelDisplayName] = useState<string | null>(null);
  // This model's own files (Task Configuration Parity plan, Phase 1) — feeds
  // BpmnCanvas's JSON Schema Filename dropdown. Same fetch as groupInfo above
  // (ProcessModelDetailResponse carries both), so no extra request.
  const [modelFiles, setModelFiles] = useState<ProcessModelDetailFile[]>([]);
  // Every process model in this tenant (Task Configuration Parity plan,
  // Phase 3) — feeds Call Activity's "Search" picker. Cross-model, so a
  // separate fetch from modelFiles above (which is scoped to *this* model).
  const [processModels, setProcessModels] = useState<CallActivitySearchProcessModel[]>([]);
  const processIoRequests = useRef(new Map<string, Promise<CallActivityProcessIo>>());
  const [newFileOpen, setNewFileOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [viewXmlOpen, setViewXmlOpen] = useState(false);
  const [viewXml, setViewXml] = useState<string | null>(null);
  // The XML editor's in-progress edit lives here, not in the dialog: dialog-
  // local state seeded from `viewXml` was restored to the saved snapshot on
  // any remount, wiping the user's edits (draft preservation).
  const [viewXmlDraft, setViewXmlDraft] = useState<string | null>(null);
  const [viewXmlError, setViewXmlError] = useState<string | null>(null);
  const [leaveTo, setLeaveTo] = useState<string | null>(null);
  const [settingPrimary, setSettingPrimary] = useState(false);
  // Lifecycle status from the detail fetch; null until it resolves so no
  // Publish/Start button flashes for the wrong state.
  const [modelStatus, setModelStatus] = useState<ProcessModelStatus | null>(null);
  const [timerStartSchedules, setTimerStartSchedules] = useState<ProcessModelTimerStartSchedule[] | null>(null);
  const [versionState, setVersionState] = useState<ProcessModelVersionState>({});
  const revisionRef = useRef<string | null | undefined>(undefined);
  const fileRevision = useRef<string | undefined>();
  const [canvasVersion, setCanvasVersion] = useState(0);
  const updateVersion = useCallback((version: ProcessModelVersionState) => {
    revisionRef.current = version.working_revision;
    setVersionState({
      manual_start_available: version.manual_start_available,
      working_revision: version.working_revision,
      published_version: version.published_version,
      draft_version: version.draft_version,
      has_unpublished_changes: version.has_unpublished_changes,
      library_update_available: version.library_update_available,
    });
  }, []);
  const versionPermissions = useProcessModelVersionPermissions(
    modifiedId, effectiveTenantId, Boolean(versionState.working_revision),
  );
  const [lifecycleBusy, setLifecycleBusy] = useState<'publishing' | 'starting' | null>(null);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);
  const [startedWhileEditing, setStartedWhileEditing] = useState<number | null>(null);
  const [versionFeedback, setVersionFeedback] = useState('');

  useEffect(() => {
    if (!modifiedId || !file) {
      setXml(null);
      setLoading(false);
      setNotFound(!modifiedId || !file);
      setError(null);
      return;
    }

    let cancelled = false;
    fileRevision.current = undefined;
    setLoading(true);
    setNotFound(false);
    setError(null);

    fetchProcessModelWorkingFile(modifiedId, file, tenantId)
      .then(({ content, revision }) => {
        if (!cancelled) {
          fileRevision.current = revision;
          setXml(content);
          setSavePhase('saved');
        }
      })
      .catch((err: unknown) => {
        if (cancelled) {
          return;
        }
        setXml(null);
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
          setError(null);
          return;
        }
        setNotFound(false);
        setError(err instanceof Error ? err.message : i18n.t('modeler.page.loadFileFailed'));
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [modifiedId, file, tenantId]);

  useEffect(() => {
    setVersionFeedback('');
    if (!modifiedId) {
      setGroupInfo(null);
      setModelFiles([]);
      setModelStatus(null);
      setTimerStartSchedules(null);
      return undefined;
    }

    let cancelled = false;
    setModelStatus(null);
    setTimerStartSchedules(null);
    updateVersion({});
    setModelStatus(null);
    fetchProcessModelDetail(modifiedId, tenantId)
      .then((detail) => {
        if (!cancelled) {
          setGroupInfo({ id: detail.group_id, displayName: detail.group_display_name });
          setModelDisplayName(detail.display_name);
          setModelFiles(detail.files);
          setModelStatus(normalizeProcessModelStatus(detail.status));
          setTimerStartSchedules(detail.timer_start_schedules);
          updateVersion(detail);
          // Under All Tenants the backend resolves the owning tenant for us;
          // keep it so saves target that tenant instead of failing closed.
          setResolvedTenantId(detail.tenant_id ?? null);
        }
      })
      .catch(() => {
        // Breadcrumb degrades to the raw group id below, and the JSON Schema
        // dropdown degrades to empty — neither is worth a visible error for
        // what's otherwise a background enrichment fetch.
      });

    return () => {
      cancelled = true;
    };
  }, [modifiedId, tenantId, updateVersion]);

  useEffect(() => {
    let cancelled = false;
    fetchProcessModels(tenantId)
      .then((models) => {
        if (!cancelled) {
          setProcessModels(
            // The API returns catalog paths plus the BPMN process ids stored
            // for each model. Keep the model path encoded for detail routes;
            // the search dialog selects an actual BPMN process id for
            // bpmn:calledElement, and the Launch Editor arrow maps that id
            // back to this model path.
            models.map((m) => ({
              id: encodeProcessModelId(m.id),
              tenantId: m.tenant_id,
              displayName: m.display_name,
              groupDisplayName: m.group_display_name,
              processes: (m.bpmn_processes ?? []).map((process) => ({
                id: process.id,
                fileName: process.file_name,
              })),
            })),
          );
        }
      })
      .catch(() => {
        // Search picker degrades to an empty result list — not worth a
        // visible error for what's otherwise a background enrichment fetch.
      });

    return () => {
      cancelled = true;
    };
  }, [tenantId]);

  // Shared DMN files for Business Rule Tasks. Like the searches above, the
  // field only loses its options when this fails.
  const [dmnLibrary, setDmnLibrary] = useState<DmnLibraryItem[]>([]);
  const offersLibrary = canReadDmnLibrary && Boolean(decisionRegistryEnabled) && !needsTenantToWrite;
  useEffect(() => {
    setDmnLibrary([]);
    if (!offersLibrary) return undefined;
    let cancelled = false;
    fetchDmnLibrary(effectiveTenantId)
      .then((items) => { if (!cancelled) setDmnLibrary(items); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [effectiveTenantId, offersLibrary]);

  // Call Activity's "Launch Editor" (Task Configuration Parity plan, Phase
  // 3) — resolves the called process model's *primary* file (same lookup
  // ProcessModelOverview.tsx already uses for its own "Open in modeler"
  // link) and navigates there.
  const handleLaunchCallActivityEditor = useCallback(
    (calledProcessModelId: string, currentFileName?: string) => {
      setLifecycleError(null);
      const matches = processModels.flatMap((model) =>
        model.processes
          .filter((process) => process.id === calledProcessModelId)
          .map((process) => ({ model, process })),
      ).filter(({ model }) => !effectiveTenantId || model.tenantId === effectiveTenantId);
      if (matches.length === 1) {
        const { model, process } = matches[0];
        const params = new URLSearchParams(searchParams);
        params.set('bpmnProcessId', calledProcessModelId);
        navigate(
          `/processes/${encodeProcessModelId(model.id)}/modeler/${encodeURIComponent(process.fileName)}?${params}`,
        );
        return;
      }
      if (matches.length === 0 && currentFileName && effectiveTenantId) {
        // A draft may call another process declared in the same BPMN file.
        // It is intentionally absent from the published-model catalog, so
        // keep the current model/file and open the matching BPMN diagram.
        const params = new URLSearchParams(searchParams);
        params.set('bpmnProcessId', calledProcessModelId);
        navigate(
          `/processes/${modifiedId}/modeler/${encodeURIComponent(currentFileName)}?${params}`,
        );
        return;
      }
      if (matches.length !== 1) {
        const message = matches.length === 0
          ? `Could not find a BPMN process with ID "${calledProcessModelId}". Publish its process model in this tenant, or use Search to select an available process.`
          : `More than one published BPMN process has ID "${calledProcessModelId}". Make the process ID unique before opening its editor.`;
        setLifecycleError(message);
      }
    },
    [effectiveTenantId, modifiedId, navigate, processModels, searchParams],
  );

  const handleFetchCallActivityProcessIo = useCallback(async (processId: string) => {
    if (!effectiveTenantId) {
      return Promise.reject(new Error('Select a tenant before loading called process declarations.'));
    }
    let matches = processModels.flatMap((model) =>
      model.tenantId === effectiveTenantId
        ? model.processes
          .filter((process) => process.id === processId)
          .map((process) => ({ model, process }))
        : [],
    );
    if (matches.length === 0) {
      const currentTenantModels = (await fetchProcessModels(effectiveTenantId)).map((model) => ({
        id: encodeProcessModelId(model.id),
        tenantId: model.tenant_id,
        displayName: model.display_name,
        groupDisplayName: model.group_display_name,
        processes: (model.bpmn_processes ?? []).map((process) => ({ id: process.id, fileName: process.file_name })),
      }));
      matches = currentTenantModels.flatMap((model) =>
        model.tenantId === effectiveTenantId
          ? model.processes
            .filter((process) => process.id === processId)
            .map((process) => ({ model, process }))
          : [],
      );
    }
    if (matches.length !== 1) {
      const message = matches.length === 0
        ? `Could not find process "${processId}" in the active tenant's available models.`
        : `Process ID "${processId}" is ambiguous in the active tenant.`;
      throw new Error(message);
    }

    const [{ model, process }] = matches;
    const cacheKey = `${effectiveTenantId}:${model.id}:${process.fileName}:${processId}`;
    const cached = processIoRequests.current.get(cacheKey);
    if (cached) return cached;

    let request: Promise<CallActivityProcessIo>;
    request = fetchProcessModelFileContent(model.id, process.fileName, effectiveTenantId)
      .then((xml) => parseCallActivityProcessIo(xml, processId))
      .finally(() => {
        // Share in-flight reads between the input and output panels, but do
        // not retain stale declarations after the child BPMN is edited.
        if (processIoRequests.current.get(cacheKey) === request) {
          processIoRequests.current.delete(cacheKey);
        }
      });
    processIoRequests.current.set(cacheKey, request);
    return request;
  }, [effectiveTenantId, processModels]);

  // Service Task's connector operator dropdown (Task Configuration Parity
  // plan, Phase 4). Spike outcome: m8flow-frontend's own `/service-tasks`
  // call has no matching backend route; `GET /connectors-grouped` is the
  // real, working source (same one the Connectors page itself uses) —
  // flattened here from "grouped by connector" into the flat
  // `{id, parameters}[]` shape bpmn-js-spiffworkflow's
  // ServiceTaskOperatorSelect expects.
  const handleFetchServiceTaskOperators = useCallback(async () => {
    return flattenConnectorGroupsToOperators(await fetchConnectorsGrouped());
  }, []);

  const handleFetchConnectorProfiles = useCallback(
    (connectorType: string) => fetchConnectorProfilesForPicker(connectorType, tenantId),
    [tenantId],
  );

  const handleRunScriptUnitTest = useCallback(
    (input: {
      python_script: string;
      input_json: Record<string, unknown>;
      expected_output_json: Record<string, unknown>;
    }) => runScriptUnitTest(modifiedId, input, effectiveTenantId),
    [modifiedId, effectiveTenantId],
  );

  // JSON Schema "Launch Editor" (User Task Web Form). Create Files writes
  // *-schema.json / *-uischema.json / *-exampledata.json via POST; later
  // edits PUT the same files. After create, the listenEvent binds the
  // schema filename onto the selected task.
  const handleReadModelFile = useCallback(
    (name: string) => fetchProcessModelFileContent(modifiedId, name, tenantId),
    [modifiedId, tenantId],
  );
  const handleWriteModelFile = useCallback(
    async (name: string, content: string) => {
      const result = await saveProcessModelFileContent(modifiedId, name, content, effectiveTenantId, revisionRef.current);
      fileRevision.current = result.working_revision ?? undefined;
      updateVersion(result);
    },
    [modifiedId, effectiveTenantId, updateVersion],
  );
  const handleCreateModelFile = useCallback(
    async (name: string, content: string) => {
      const result = await createProcessModelFile(modifiedId, { file_name: name, content }, effectiveTenantId, revisionRef.current);
      fileRevision.current = result.working_revision ?? undefined;
      updateVersion(result);
    },
    [modifiedId, effectiveTenantId, updateVersion],
  );
  const handleFormFilesChanged = useCallback(() => {
    void fetchProcessModelDetail(modifiedId, tenantId)
      .then((detail) => {
        setGroupInfo({ id: detail.group_id, displayName: detail.group_display_name });
        setModelFiles(detail.files);
      })
      .catch(() => {
        // Dropdown refresh is best-effort — the new filename is already
        // written onto the task via the Launch Editor listenEvent.
      });
  }, [modifiedId, tenantId]);

  // Business Rule Task's "Launch Editor" (Task Configuration Parity plan,
  // Phase 2) — navigates to the chosen .dmn file's own modeler page, reusing
  // this same route (DiagramCanvas dispatches to DmnCanvas by extension).
  // m8flow-frontend's own onLaunchDmnEditor is a no-op today (its one real
  // consumer, TemplateFileDiagramPage, never wires anything real here) —
  // this is a genuine improvement, not a straight port.
  const handleLaunchDmnEditor = useCallback(
    (name: string) => {
      navigate(`/processes/${modifiedId}/modeler/${encodeURIComponent(name)}`);
    },
    [navigate, modifiedId],
  );

  const handleDirtyChange = useCallback((dirty: boolean) => {
    // Only 'saved' <-> 'dirty' react to canvas edits/undo; 'saving' and the
    // brief 'error' flash own the pill until they resolve on their own.
    setSavePhase((phase) => {
      if (phase === 'saving' || phase === 'error') return phase;
      return dirty ? 'dirty' : 'saved';
    });
  }, []);

  const handleSave = useCallback(async () => {
    if (!canManageCatalog || !canvasRef.current) return;
    setSavePhase('saving');
    setLifecycleError(null);
    try {
      const { xml, baseline } = await canvasRef.current.saveXML();
      const result = await saveProcessModelFileContent(
        modifiedId, file, xml, effectiveTenantId, fileRevision.current ?? revisionRef.current,
      );
      fileRevision.current = result.working_revision ?? undefined;
      updateVersion(result);
      const stillDirty = canvasRef.current.markSaved(baseline);
      setSavePhase(stillDirty ? 'dirty' : 'saved');
    } catch (err) {
      if (err instanceof ApiError && err.serverMessage) setLifecycleError(err.serverMessage);
      else if (err instanceof NetworkError) setLifecycleError(err.message);
      setSavePhase('error');
      setTimeout(() => setSavePhase('dirty'), ERROR_FLASH_MS);
    }
  }, [modifiedId, file, effectiveTenantId, canManageCatalog, updateVersion]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        if (savePhase === 'dirty') {
          void handleSave();
        }
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [savePhase, handleSave]);

  async function handleDownload() {
    if (!canvasRef.current) return;
    const { xml } = await canvasRef.current.saveXML();
    downloadTextFile(file || 'diagram.bpmn', xml);
  }

  const fileLower = file.toLowerCase();
  const isBpmn = fileLower.endsWith('.bpmn');
  const isDiagram = isBpmn || fileLower.endsWith('.dmn');
  const currentFileMeta = modelFiles.find((entry) => entry.name === file);
  // Before the detail list arrives, assume primary so Delete does not flash
  // on the seed BPMN. Once the list is known, a file missing from it (just
  // created, list not yet refreshed) is not primary.
  const isPrimary = currentFileMeta ? currentFileMeta.primary : modelFiles.length === 0;
  // a.bpmn that is not primary is still not what the process runs --
  // the toolbar's "Set as primary" button was the only hint, and testers read
  // the "Saved" pill as proof their upload had taken effect instead.
  const primaryFileName = modelFiles.find((entry) => entry.primary)?.name;
  const showNotPrimary = isBpmn && !isPrimary && Boolean(primaryFileName);

  const allowLeaveRef = useRef(false);
  // 'saving' and 'error' still hold edits the server has not confirmed; leaving
  // mid-save can abort the request and lose them, so guard every non-saved phase.
  const dirty = savePhase !== 'saved';
  useBeforeUnload(
    useCallback(
      (event) => {
        if (dirty) event.preventDefault();
      },
      [dirty],
    ),
  );
  // BrowserRouter is not a data router, so useBlocker cannot run here. Capture
  // in-app <a href> clicks while dirty and confirm before navigate(); tab close
  // is covered by useBeforeUnload above.
  useEffect(() => {
    if (!dirty) return undefined;
    function onClick(event: MouseEvent) {
      if (allowLeaveRef.current || event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = (event.target as Element | null)?.closest('a[href]');
      if (!(anchor instanceof HTMLAnchorElement)) return;
      const href = anchor.getAttribute('href');
      if (!href || href.startsWith('mailto:') || href.startsWith('tel:')) return;
      const url = new URL(href, window.location.origin);
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      event.preventDefault();
      event.stopPropagation();
      setLeaveTo(`${url.pathname}${url.search}${url.hash}`);
    }
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, [dirty]);

  /** writes the edited XML back and re-seeds the canvas from it.
   * `setXml` is all the canvas plumbing needed — BpmnCanvas and DmnCanvas
   * both re-run their import effect on the `xml` prop, which also resets
   * their dirty baseline, so any canvas edits the text overrode are dropped
   * along with the stale command stack. */
  async function handleSaveXml(next: string) {
    const result = await saveProcessModelFileContent(
      modifiedId, file, next, effectiveTenantId, fileRevision.current ?? revisionRef.current,
    );
    fileRevision.current = result.working_revision ?? undefined;
    updateVersion(result);
    setXml(next);
    setSavePhase('saved');
    setViewXmlOpen(false);
  }

  async function handleViewXml() {
    setViewXmlOpen(true);
    setViewXml(null);
    setViewXmlDraft(null);
    setViewXmlError(null);
    try {
      const current = canvasRef.current ? (await canvasRef.current.saveXML()).xml : xml;
      setViewXml(current ?? '');
    } catch (err) {
      setViewXmlError(err instanceof Error ? err.message : t('modeler.page.exportXmlFailed'));
    }
  }

  async function handleSetPrimary() {
    setSettingPrimary(true);
    try {
      const result = await updateProcessModel(
        modifiedId, { primary_file_name: file }, effectiveTenantId, fileRevision.current ?? revisionRef.current,
      );
      fileRevision.current = result.working_revision ?? undefined;
      updateVersion(result);
      try {
        const detail = await fetchProcessModelDetail(modifiedId, tenantId);
        setGroupInfo({ id: detail.group_id, displayName: detail.group_display_name });
        setModelFiles(detail.files);
      } catch {
        // Primary is already written; the star just won't hide until next load.
      }
    } finally {
      setSettingPrimary(false);
    }
  }

  async function handlePublish() {
    setLifecycleBusy('publishing');
    setLifecycleError(null);
    try {
      const revision = fileRevision.current ?? revisionRef.current;
      const identity = revision && modelStatus !== 'paused'
        ? await publishProcessModel(modifiedId, revision, effectiveTenantId)
        : await updateProcessModel(modifiedId, { status: 'published' }, effectiveTenantId, revision);
      setModelStatus(normalizeProcessModelStatus(identity.status ?? 'published'));
      setTimerStartSchedules(null);
      try {
        const detail = await fetchProcessModelDetail(modifiedId, tenantId);
        setTimerStartSchedules(detail.timer_start_schedules);
        updateVersion(detail);
      } catch {
        // Lifecycle transition succeeded; schedule status can refresh on the
        // next model load if this follow-up detail request is unavailable.
      }
      fileRevision.current = identity.working_revision ?? undefined;
      updateVersion(identity);
    } catch (err: unknown) {
      setLifecycleError(
        err instanceof ApiError && err.serverMessage
          ? err.serverMessage
          : err instanceof Error
            ? err.message
            : t('modeler.page.publishFailed'),
      );
    } finally {
      setLifecycleBusy(null);
    }
  }

  async function handleWorkingVersionChanged(identity: ProcessModelIdentity) {
    updateVersion(identity);
    setModelStatus(identity.status);
    setLifecycleError(null);
    setSavePhase('saved');
    setViewXmlOpen(false);
    setViewXmlDraft(null);
    try {
      const detail = await fetchProcessModelDetail(modifiedId, effectiveTenantId);
      setModelFiles(detail.files);
      if (!detail.files.some((entry) => entry.name === file)) {
        const primary = detail.files.find((entry) => entry.primary);
        if (primary) {
          allowLeaveRef.current = true;
          navigate(`/processes/${modifiedId}/modeler/${encodeURIComponent(primary.name)}${window.location.search}`, { replace: true });
        }
        return;
      }
      const next = await fetchProcessModelWorkingFile(modifiedId, file, effectiveTenantId);
      fileRevision.current = next.revision;
      setXml(next.content);
      setCanvasVersion((version) => version + 1);
    } catch (err) {
      setLifecycleError(err instanceof Error ? err.message : t('modeler.page.loadFileFailed'));
    }
  }

  async function handleStart() {
    setLifecycleBusy('starting');
    setLifecycleError(null);
    setStartedWhileEditing(null);
    try {
      const detail = await fetchProcessModelDetail(modifiedId, effectiveTenantId).catch(() => null);
      const result = await start(modifiedId, effectiveTenantId, detail?.collaboration_participants, detail?.start_conditions);
      if (!result) {
        setLifecycleBusy(null);
        return;
      }
      if (savePhase !== 'saved') {
        setStartedWhileEditing(result.id);
        setLifecycleBusy(null);
        return;
      }
      allowLeaveRef.current = true;
      navigate(`/process-instances/${result.id}`);
    } catch (err: unknown) {
      setLifecycleError(startErrorMessage(err, modelDisplayName || modifiedId));
      setLifecycleBusy(null);
    }
  }

  async function handleConfirmDelete() {
    setDeleting(true);
    try {
      await deleteProcessModelFile(modifiedId, file, effectiveTenantId, revisionRef.current);
      allowLeaveRef.current = true;
      setSavePhase('saved');
      setDeleteOpen(false);
      navigate(`/processes/${modifiedId}`);
    } catch {
      setDeleting(false);
    }
  }

  // Process Groups / Group / Model / file — the model crumb links straight
  // back to its detail page (old-UI parity). Labels fall back to raw id
  // segments until (or if never) the detail fetch resolves.
  const groupId = groupInfo?.id ?? modifiedId.split(':')[0] ?? '';
  const groupLabel = groupInfo?.displayName || groupId || t('modeler.page.processGroupFallback');
  const modelLabel = modelDisplayName || modifiedId.split(':').pop() || t('modeler.page.processModelFallback');
  // Carry an explicit ?tenantId through, same as the Processes list does.
  const explicitTenantId = searchParams.get('tenantId');
  const modelHref = `/processes/${modifiedId}${
    explicitTenantId ? `?tenantId=${encodeURIComponent(explicitTenantId)}` : ''
  }`;

  return (
    <div className="flex h-screen min-w-0 flex-1 flex-col">
      {picker}
      <header className="flex flex-none flex-col gap-3 border-b border-border px-6 py-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
          <Breadcrumbs
            className="min-w-0 max-w-full overflow-hidden text-[13.5px] text-muted-foreground lg:max-w-[55%] [&>ol]:flex-nowrap [&>ol>li]:min-w-0"
            LinkComponent={RouterBreadcrumbLink}
            linkClassName="min-w-0 truncate text-info font-normal"
            lastClassName="min-w-0 truncate font-mono"
            items={[
              { label: t('modeler.page.processGroups'), href: '/processes' },
              {
                label: groupLabel,
                href: groupId ? `/processes?group=${encodeURIComponent(groupId)}` : '/processes',
              },
              { label: modelLabel, href: modelHref },
              { label: file },
            ]}
          />
          {modelStatus ? (
            <span
              className="min-w-0 max-w-full"
              title={processModelStatusHint(modelStatus)}
              data-testid="modeler-model-status"
            >
              <ProcessModelVersionStatus status={modelStatus} {...versionState} />
            </span>
          ) : null}
        </div>
        <ModelerFileToolbar
          versionHistory={versionPermissions?.history && (
            <ProcessModelVersionHistory
              key={`${effectiveTenantId}/${modifiedId}`}
              modifiedId={modifiedId}
              tenantId={effectiveTenantId}
              revision={fileRevision.current ?? versionState.working_revision}
              canRestore={versionPermissions.restore && !needsTenantToWrite && savePhase !== 'saving'}
              unsaved={savePhase === 'dirty' || savePhase === 'error'}
              onChanged={(identity, message) => {
                setVersionFeedback(message);
                void handleWorkingVersionChanged(identity);
              }}
            />
          )}
          savePhase={savePhase}
          fileLoaded={xml != null}
          canCreateFile={canCreateModelFile}
          canDeleteFile={canDeleteModelFile}
          canSetPrimary={canSetPrimary}
          isPrimary={isPrimary}
          isBpmn={isBpmn}
          isDiagram={isDiagram}
          onSave={() => void handleSave()}
          onDownload={() => void handleDownload()}
          onNewFile={() => setNewFileOpen(true)}
          onDelete={() => setDeleteOpen(true)}
          onSetPrimary={() => void handleSetPrimary()}
          onViewXml={() => void handleViewXml()}
          status={modelStatus}
          pendingDraft={canPublishAgain(versionState)}
          versioned={Boolean(versionState.working_revision)}
          timerStartSchedules={timerStartSchedules}
          onPublish={
            (versionState.working_revision && modelStatus !== 'paused' ? versionPermissions?.publish : canManageProcessModels)
              && !needsTenantToWrite ? () => void handlePublish() : undefined
          }
          onStart={(versionState.working_revision ? versionPermissions?.start : canStartProcesses)
            && versionState.manual_start_available !== false
            && !needsTenantToWrite ? () => void handleStart() : undefined}
          lifecycleBusy={lifecycleBusy}
        />
      </header>
      <div role="status" className="min-w-0 flex-none px-6">
        {versionFeedback && (
          <Alert tone="success" role={undefined} className="mt-3 min-w-0 [overflow-wrap:anywhere]">
            {versionFeedback}
          </Alert>
        )}
      </div>
      {startedWhileEditing != null && (
        <p className="flex-none px-6 pt-3 text-sm" role="status">
          {t('common.modelVersions.startedWhileEditing')}{' '}
          <Link className="text-info underline" to={`/process-instances/${startedWhileEditing}`}>
            {t('common.modelVersions.openInstance')}
          </Link>
        </p>
      )}
      {lifecycleError ? (
        <p className="flex-none px-6 pt-3 text-sm text-destructive" role="alert">
          {lifecycleError}
        </p>
      ) : null}

      {/* `isolate`: diagram-js draws its context pad at z-index 100
          and its popup menus at 200 (diagram-js.css). Without a stacking
          context here they compete in the root layer and paint over the
          app's z-50 Radix dialogs — see the per-dialog `z-[1000]` escapes in
          EditorDialog and CallActivitySearchDialog, which this makes
          unnecessary for any new dialog. `isolation` creates a stacking
          context but not a containing block, so the popup's `position: fixed`
          still positions against the viewport. */}
      <main className="isolate flex min-h-0 flex-1 flex-col">
        {xml != null && showNotPrimary ? (
          <div className="flex-none px-6 pt-3">
            <NotPrimaryBanner
              primaryFileName={primaryFileName as string}
              onSetPrimary={canSetPrimary ? () => void handleSetPrimary() : undefined}
              submitting={settingPrimary}
            />
          </div>
        ) : null}
        <div className="flex min-h-0 flex-1 flex-col">
          {loading ? (
            <p className="p-6 text-sm text-muted-foreground" aria-busy="true">
              {t('modeler.page.loadingFile')}
            </p>
          ) : notFound ? (
            <p className="p-6 text-sm text-muted-foreground" role="status">
              {t('modeler.page.fileNotFound')}
            </p>
          ) : error ? (
            <p className="p-6 text-sm text-destructive" role="alert">
              {error}
            </p>
          ) : xml != null ? (
            <DiagramCanvas
              key={canvasVersion}
              readOnly={!canManageCatalog}
              ref={canvasRef}
              fileName={file}
              xml={xml}
              onDirtyChange={handleDirtyChange}
              files={modelFiles}
              listAllDecisions={Boolean(decisionRegistryEnabled)}
              dmnLibrary={dmnLibrary}
              onLaunchLibraryDmn={canReadDmnLibrary ? (key) => {
                const to = dmnPagePath(key, tenantId);
                if (dirty) setLeaveTo(to);
                else navigate(to);
              } : undefined}
              onReadFile={handleReadModelFile}
              onWriteFile={handleWriteModelFile}
              onCreateFile={handleCreateModelFile}
              onFilesChanged={handleFormFilesChanged}
              onLaunchDmnEditor={handleLaunchDmnEditor}
              processModels={processModels.filter((model) => model.tenantId === effectiveTenantId)}
              currentProcessModel={effectiveTenantId ? {
                id: encodeProcessModelId(modifiedId),
                tenantId: effectiveTenantId,
                displayName: modelDisplayName ?? modifiedId,
                groupDisplayName: groupInfo?.displayName ?? '',
                fileName: file,
              } : undefined}
              onLaunchCallActivityEditor={handleLaunchCallActivityEditor}
              onFetchCallActivityProcessIo={handleFetchCallActivityProcessIo}
              initialProcessId={searchParams.get('bpmnProcessId')}
              onFetchServiceTaskOperators={handleFetchServiceTaskOperators}
              onFetchConnectorProfiles={handleFetchConnectorProfiles}
              onRunScriptUnitTest={handleRunScriptUnitTest}
            />
          ) : null}
        </div>
      </main>
      <UnsavedChangesDialog
        open={leaveTo != null}
        onStay={() => setLeaveTo(null)}
        onLeave={() => {
          const to = leaveTo;
          allowLeaveRef.current = true;
          setLeaveTo(null);
          if (to) navigate(to);
        }}
      />
      <DeleteFileDialog
        open={deleteOpen}
        fileName={file}
        submitting={deleting}
        onCancel={() => { if (!deleting) setDeleteOpen(false); }}
        onConfirm={() => void handleConfirmDelete()}
      />
      {viewXmlOpen ? (
        <Suspense fallback={null}>
          <XmlEditorDialog
            fileName={file}
            xml={viewXml}
            draft={viewXmlDraft}
            onDraftChange={setViewXmlDraft}
            loadError={viewXmlError}
            canEdit={canManageCatalog}
            onClose={() => setViewXmlOpen(false)}
            onSave={handleSaveXml}
          />
        </Suspense>
      ) : null}
      {canCreateModelFile ? (
        <AddProcessModelFileDialog
          open={newFileOpen}
          onClose={() => setNewFileOpen(false)}
          existingNames={modelFiles.map((entry) => entry.name)}
          onCreate={async (input) => {
            updateVersion(await createProcessModelFile(modifiedId, input, effectiveTenantId, revisionRef.current));
          }}
          onCreated={(fileName) => {
            setNewFileOpen(false);
            setModelFiles((prev) =>
              prev.some((entry) => entry.name === fileName)
                ? prev
                : [
                    ...prev,
                    {
                      name: fileName,
                      size_bytes: 0,
                      updated_at: new Date(0).toISOString(),
                      primary: false,
                    },
                  ],
            );
            void fetchProcessModelDetail(modifiedId, tenantId)
              .then((detail) => {
                setGroupInfo({ id: detail.group_id, displayName: detail.group_display_name });
                setModelFiles(detail.files);
              })
              .catch(() => {
                // Delete/primary chrome falls back from the optimistic list.
              });
            if (fileOpensInModeler(fileName)) {
              navigate(`/processes/${modifiedId}/modeler/${encodeURIComponent(fileName)}`);
            } else {
              navigate(`/processes/${modifiedId}`);
            }
          }}
        />
      ) : null}
    </div>
  );
}
