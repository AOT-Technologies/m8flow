// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useBeforeUnload, useNavigate, useParams } from 'react-router-dom';

import i18n from '@/i18n';
import { Alert } from '@/components/library/alert/Alert';
import { NetworkError } from '@/lib/networkErrors';
import { ApiError, fetchConnectorsGrouped } from '@/lib/api';
import { fetchConnectorProfilesForPicker } from '@/lib/connectorsApi';
import { downloadTextFile } from '@/lib/download';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import {
  contentTypeForTemplateFileName,
  fetchTemplate,
  fetchTemplateFileContent,
  saveTemplateFileContent,
  templateErrorMessage,
  templateModelerFilePath,
  type Template,
} from '@/lib/templatesApi';
import { Breadcrumbs, type BreadcrumbLinkProps } from '@/components/library/breadcrumbs/Breadcrumbs';
import { Pill } from '@/components/library/pill/Pill';
import { DiagramCanvas } from '@/pages/process-model-modeler/components/DiagramCanvas';
import type { DiagramCanvasHandle } from '@/pages/process-model-modeler/components/DiagramCanvasHandle';
import type { BpmnCanvasServiceTaskOperator } from '@/pages/process-model-modeler/components/BpmnCanvas';
import { ModelerFileToolbar, type ModelerSavePhase } from '@/pages/process-model-modeler/components/ModelerFileToolbar';
import { UnsavedChangesDialog } from '@/pages/process-model-modeler/components/ModelerFileDialogs';
import { isActiveTenantTemplate } from './components/templateGalleryPermissions';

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
 * One template file in DiagramCanvas — `/templates/:id/modeler/:fileName`
 * (Templates to 100%). Dispatch is the process modeler's
 * (`bpmn` / `dmn` / `form` / `text`). Saving a published template forks a
 * draft; this page re-anchors on the returned id.
 */
export default function TemplateFileModelerPage() {
  const { t } = useTranslation();
  const { templateId: templateIdParam, fileName: fileNameParam } = useParams<{
    templateId: string;
    fileName: string;
  }>();
  const { activeTenantId, scopedTenantId } = useActiveTenant();
  const { canUpdateTemplateFiles } = useCapabilities();
  const navigate = useNavigate();
  const canvasRef = useRef<DiagramCanvasHandle>(null);

  const parsedId = templateIdParam ? Number(templateIdParam) : NaN;
  const validId = Number.isFinite(parsedId);
  const file = fileNameParam ?? '';

  const [template, setTemplate] = useState<Template | null>(null);
  const canEdit = canUpdateTemplateFiles && template !== null && isActiveTenantTemplate(template, activeTenantId);
  const [xml, setXml] = useState<string | null>(null);
  const [loading, setLoading] = useState(validId && Boolean(file));
  const [notFound, setNotFound] = useState(!validId || !file);
  const [error, setError] = useState<string | null>(null);
  const [savePhase, setSavePhase] = useState<SavePhase>('saved');
  const [saveError, setSaveError] = useState<string | null>(null);
  const currentIdRef = useRef<number | null>(null);
  const allowLeaveRef = useRef(false);
  const [leaveTo, setLeaveTo] = useState<string | null>(null);

  useEffect(() => {
    if (!validId || !file) {
      setTemplate(null);
      setXml(null);
      setLoading(false);
      setNotFound(true);
      return undefined;
    }

    let cancelled = false;
    setLoading(true);
    setNotFound(false);
    setError(null);

    fetchTemplate(parsedId, { includeContents: false })
      .then(async (tpl) => {
        if (cancelled) return;
        currentIdRef.current = tpl.id;
        const listed = (tpl.files ?? []).some((entry) => entry.fileName === file);
        if (!listed) {
          setTemplate(tpl);
          setXml(null);
          setNotFound(true);
          return;
        }
        const content = await fetchTemplateFileContent(tpl.id, file);
        if (cancelled) return;
        setTemplate(tpl);
        setXml(content);
        setSavePhase('saved');
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setTemplate(null);
        setXml(null);
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
        } else {
          setError(templateErrorMessage(err, i18n.t('templates.errors.loadFile')));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [parsedId, validId, file]);

  const reanchorIfForked = useCallback(
    (updated: Template) => {
      const previous = currentIdRef.current;
      currentIdRef.current = updated.id;
      setTemplate(updated);
      if (previous != null && updated.id !== previous) {
        navigate(templateModelerFilePath(updated.id, file), { replace: true });
      }
    },
    [file, navigate],
  );

  const handleDirtyChange = useCallback((dirty: boolean) => {
    setSavePhase((phase) => {
      if (phase === 'saving' || phase === 'error') return phase;
      return dirty ? 'dirty' : 'saved';
    });
  }, []);

  const handleSave = useCallback(async () => {
    if (!canEdit || !canvasRef.current || currentIdRef.current == null) return;
    setSavePhase('saving');
    setSaveError(null);
    try {
      const { xml, baseline } = await canvasRef.current.saveXML();
      const updated = await saveTemplateFileContent(
        currentIdRef.current,
        file,
        xml,
        contentTypeForTemplateFileName(file),
      );
      const stillDirty = canvasRef.current.markSaved(baseline);
      setSavePhase(stillDirty ? 'dirty' : 'saved');
      reanchorIfForked(updated);
    } catch (err) {
      if (err instanceof NetworkError) setSaveError(err.message);
      setSavePhase('error');
      setTimeout(() => setSavePhase('dirty'), ERROR_FLASH_MS);
    }
  }, [file, reanchorIfForked, canEdit]);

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
    downloadTextFile(file, xml, contentTypeForTemplateFileName(file));
  }

  const handleReadFile = useCallback(
    (name: string) => fetchTemplateFileContent(currentIdRef.current ?? parsedId, name),
    [parsedId],
  );
  const handleWriteFile = useCallback(
    async (name: string, content: string) => {
      if (currentIdRef.current == null) return;
      const updated = await saveTemplateFileContent(
        currentIdRef.current,
        name,
        content,
        contentTypeForTemplateFileName(name),
      );
      reanchorIfForked(updated);
    },
    [reanchorIfForked],
  );
  const handleFormFilesChanged = useCallback(() => {
    const id = currentIdRef.current;
    if (id == null) return;
    void fetchTemplate(id)
      .then((updated) => setTemplate(updated))
      .catch(() => {});
  }, []);
  const handleLaunchDmnEditor = useCallback(
    (name: string) => {
      const id = currentIdRef.current ?? parsedId;
      navigate(templateModelerFilePath(id, name));
    },
    [navigate, parsedId],
  );
  const handleFetchServiceTaskOperators = useCallback(async (): Promise<BpmnCanvasServiceTaskOperator[]> => {
    const groups = await fetchConnectorsGrouped();
    return groups.flatMap((group) =>
      group.operations.map((operation) => ({ id: operation.id, parameters: operation.parameters })),
    );
  }, []);
  const handleFetchConnectorProfiles = useCallback(
    (connectorType: string) => fetchConnectorProfilesForPicker(connectorType, scopedTenantId),
    [scopedTenantId],
  );

  const fileLower = file.toLowerCase();
  const isBpmn = fileLower.endsWith('.bpmn');
  const isDiagram = isBpmn || fileLower.endsWith('.dmn');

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

  return (
    <div className="flex h-screen flex-1 flex-col">
      <header className="flex flex-none items-center justify-between gap-3 border-b border-border px-6 py-3">
        <div className="flex min-w-0 items-center gap-1.5 overflow-hidden">
          <Breadcrumbs
            items={[
              { label: t('templates.title'), href: '/templates' },
              {
                label: template?.name ?? templateIdParam ?? '',
                href: validId ? `/templates/${parsedId}` : '/templates',
              },
              { label: file },
            ]}
            LinkComponent={RouterBreadcrumbLink}
            linkClassName="text-info font-normal"
            lastClassName="min-w-0 truncate font-mono"
            className="min-w-0 text-muted-foreground"
          />
          {template ? (
            <Pill tone={template.isPublished ? 'success' : 'muted'} dot={false} className="shrink-0">
              {t(template.isPublished ? 'common.modelStatus.published' : 'common.modelStatus.draft')} · v{template.version}
            </Pill>
          ) : null}
        </div>
        <ModelerFileToolbar
          savePhase={savePhase}
          fileLoaded={xml != null}
          canCreateFile={false}
          canDeleteFile={false}
          canSetPrimary={false}
          isPrimary={isBpmn}
          isBpmn={isBpmn}
          isDiagram={isDiagram}
          onSave={() => void handleSave()}
          onDownload={() => void handleDownload()}
          onViewXml={undefined}
        />
      </header>

      {saveError ? <Alert tone="error">{saveError}</Alert> : null}

      {/* `isolate`: same stacking containment as ProcessModelModelerPage —
          see the comment there. */}
      <main className="isolate min-h-0 flex-1">
        {notFound ? (
          <p className="p-6 text-sm text-muted-foreground" role="status">
            {t('templates.modeler.fileNotFound')}
          </p>
        ) : loading ? (
          <p className="p-6 text-sm text-muted-foreground" aria-busy="true">
            {t('templates.modeler.loadingFile')}
          </p>
        ) : error ? (
          <p className="p-6 text-sm text-destructive" role="alert">
            {error}
          </p>
        ) : xml != null ? (
          <DiagramCanvas
            readOnly={!canEdit}
            ref={canvasRef}
            fileName={file}
            xml={xml}
            onDirtyChange={handleDirtyChange}
            files={template?.files.map((entry) => ({ name: entry.fileName })) ?? []}
            onReadFile={handleReadFile}
            onWriteFile={handleWriteFile}
            onCreateFile={handleWriteFile}
            onFilesChanged={handleFormFilesChanged}
            onLaunchDmnEditor={handleLaunchDmnEditor}
            onFetchServiceTaskOperators={handleFetchServiceTaskOperators}
            onFetchConnectorProfiles={handleFetchConnectorProfiles}
          />
        ) : null}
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
    </div>
  );
}
