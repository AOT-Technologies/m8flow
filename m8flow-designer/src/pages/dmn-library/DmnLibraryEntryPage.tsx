// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { Download, Send, Trash2 } from 'lucide-react';

import { Alert } from '@/components/library/alert/Alert';
import { Breadcrumbs, type BreadcrumbLinkProps } from '@/components/library/breadcrumbs/Breadcrumbs';
import { ConfirmDialog } from '@/components/library/confirm-dialog/ConfirmDialog';
import { Modal } from '@/components/library/modal/Modal';
import { Pill } from '@/components/library/pill/Pill';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { Button } from '@/components/ui/button';
import { formatLocale } from '@/i18n';
import {
  deleteDmn, dmnErrorMessage, fetchDmn, fetchDmnVersion, publishDmn, restoreDmn, updateDmn, type DmnLibraryDetail,
  type DmnLibraryUsage,
} from '@/lib/dmnLibraryApi';
import { downloadTextFile } from '@/lib/download';
import { encodeProcessModelId } from '@/lib/processModelId';
import { useUnsavedChangesGuard } from '@/lib/useUnsavedChangesGuard';
import { DiagramCanvas } from '@/pages/process-model-modeler/components/DiagramCanvas';
import type { DiagramCanvasHandle } from '@/pages/process-model-modeler/components/DiagramCanvasHandle';
import { UnsavedChangesDialog } from '@/pages/process-model-modeler/components/ModelerFileDialogs';
import { SaveButton } from '@/pages/process-model-modeler/components/SaveButton';
import { SavedStatusPill } from '@/pages/process-model-modeler/components/SavedStatusPill';

import { DmnDetailsDialog } from './DmnDetailsDialog';

function RouterBreadcrumbLink({ href, className, children }: BreadcrumbLinkProps) {
  return <Link to={href} className={className}>{children}</Link>;
}

export default function DmnLibraryEntryPage() {
  const { dmnKey = '' } = useParams();
  const [searchParams] = useSearchParams();
  const { scopedTenantId } = useActiveTenant();
  // Under All tenants the list's links carry the DMN's own tenant.
  const tenantId = searchParams.get('tenantId') || scopedTenantId;
  return <DmnEditor key={JSON.stringify([tenantId, dmnKey])} dmnKey={dmnKey} tenantId={tenantId} />;
}

type OpenDialog = 'history' | 'usage' | 'details' | 'delete';

function DmnEditor({ dmnKey, tenantId }: { dmnKey: string; tenantId: string | null }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { needsTenantForWrite } = useActiveTenant();
  const canManage = useCapabilities().canManageDmnLibrary && !(needsTenantForWrite && !tenantId);
  const canvas = useRef<DiagramCanvasHandle>(null);
  const [entry, setEntry] = useState<DmnLibraryDetail | null>(null);
  const [usedBy, setUsedBy] = useState<DmnLibraryUsage[]>([]);
  // What the canvas opened. Not `entry.dmn_xml`: a save would import the diagram again.
  const [opened, setOpened] = useState<{ xml: string; version: number | null } | null>(null);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<'save' | 'publish' | 'other' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [dialog, setDialog] = useState<OpenDialog | null>(null);
  const [restoring, setRestoring] = useState<number | null>(null);
  const unsaved = dirty || busy === 'save';
  const { leaveTo, setLeaveTo, allowLeave } = useUnsavedChangesGuard(unsaved);
  const viewing = opened?.version ?? null;

  useEffect(() => {
    let cancelled = false;
    fetchDmn(dmnKey, tenantId)
      .then((result) => {
        if (cancelled) return;
        setEntry(result);
        setUsedBy(result.used_by ?? []);
        setOpened({ xml: result.dmn_xml, version: null });
      })
      .catch((err: unknown) => { if (!cancelled) setError(dmnErrorMessage(err, t('dmnLibrary.loadFailed'))); });
    return () => { cancelled = true; };
  }, [dmnKey, tenantId, t]);

  /** Runs one change at a time and shows the server's reason when it refuses. */
  const run = useCallback(async (kind: 'save' | 'publish' | 'other', change: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    setMessage(null);
    try {
      await change();
    } catch (err) {
      setError(dmnErrorMessage(err, t('dmnLibrary.failed')));
    } finally {
      setBusy(null);
    }
  }, [t]);

  const save = useCallback(() => {
    if (!entry || !canvas.current || busy) return;
    const handle = canvas.current;
    void run('save', async () => {
      const { xml, baseline } = await handle.saveXML();
      setEntry(await updateDmn(entry, { dmn_xml: xml }, tenantId));
      setDirty(handle.markSaved(baseline));
    });
  }, [busy, entry, run, tenantId]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        if (dirty && canManage) save();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [canManage, dirty, save]);

  const showVersion = (version: number) => run('other', async () => {
    const result = await fetchDmnVersion(dmnKey, version, tenantId);
    setOpened({ xml: result.dmn_xml, version });
    setDialog(null);
  });

  const backToDraft = () => entry && setOpened({ xml: entry.dmn_xml, version: null });

  async function download() {
    const xml = viewing === null && canvas.current ? (await canvas.current.saveXML()).xml : opened?.xml;
    if (xml) downloadTextFile(`${dmnKey}.dmn`, xml);
  }

  const versionNames = (versions: (string | number)[]) =>
    versions.map((version) => (version === 'latest' ? t('dmnLibrary.latest') : version)).join(', ');
  const tool = 'gap-1.5';

  return (
    <div className="flex h-screen min-w-0 flex-1 flex-col">
      <header className="flex flex-none flex-wrap items-center gap-3 border-b border-border px-6 py-3">
        <Breadcrumbs
          items={[{ label: t('dmnLibrary.title'), href: '/dmn-library' }, { label: entry?.display_name ?? dmnKey }]}
          LinkComponent={RouterBreadcrumbLink}
          linkClassName="text-info font-normal"
          className="min-w-0 text-muted-foreground"
        />
        {entry ? (
          <>
            <Pill tone={entry.latest_version ? 'success' : 'muted'}>
              {entry.latest_version
                ? t('dmnLibrary.version', { version: entry.latest_version }) : t('dmnLibrary.notPublished')}
            </Pill>
            {entry.latest_version && entry.has_unpublished_changes
              ? <Pill tone="warning">{t('dmnLibrary.unpublished')}</Pill> : null}
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <Button type="button" variant="outline" size="sm" onClick={() => setDialog('history')}>
                {t('common.modelVersions.history')}
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={() => setDialog('usage')}>
                {t('dmnLibrary.usedBy', { total: usedBy.length })}
              </Button>
              {canManage ? (
                <Button type="button" variant="outline" size="sm" disabled={busy !== null} onClick={() => setDialog('details')}>
                  {t('dmnLibrary.details')}
                </Button>
              ) : null}
              <Button type="button" variant="outline" size="sm" className={tool} onClick={() => void download()}>
                <Download className="size-3.5" aria-hidden />
                {t('modeler.toolbar.download')}
              </Button>
              {canManage ? (
                <>
                  <Button
                    type="button" variant="outline" size="sm" disabled={busy !== null}
                    className={`${tool} text-destructive hover:text-destructive`}
                    onClick={() => setDialog(usedBy.length ? 'usage' : 'delete')}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                    {t('common.delete')}
                  </Button>
                  {viewing === null ? (
                    <>
                      {dirty && busy !== 'save'
                        ? <SaveButton onClick={save} />
                        : <SavedStatusPill status={busy === 'save' ? 'saving' : 'saved'} />}
                      {entry.has_unpublished_changes ? (
                        <span className="inline-flex" title={unsaved ? t('dmnLibrary.saveFirst') : undefined}>
                          <Button
                            type="button" size="sm" className={tool} disabled={unsaved || busy !== null}
                            onClick={() => void run('publish', async () => {
                              const published = await publishDmn(entry, tenantId);
                              setEntry(published);
                              setMessage(t('dmnLibrary.published', { version: published.latest_version }));
                            })}
                          >
                            <Send className="size-3.5" aria-hidden />
                            {t(busy === 'publish' ? 'modeler.toolbar.publishing' : 'modeler.toolbar.publish')}
                          </Button>
                        </span>
                      ) : null}
                    </>
                  ) : null}
                </>
              ) : null}
            </div>
          </>
        ) : null}
      </header>

      <div role="status" className="flex-none px-6">
        {message ? <Alert tone="success" role={undefined} className="mt-3">{message}</Alert> : null}
      </div>
      {error ? <Alert tone="error" className="mx-6 mt-3 flex-none">{error}</Alert> : null}
      {viewing !== null ? (
        <div className="flex flex-none flex-wrap items-center gap-3 px-6 pt-3 text-sm">
          <p>{t('dmnLibrary.viewing', { version: viewing })}</p>
          <Button type="button" variant="outline" size="sm" onClick={backToDraft}>{t('dmnLibrary.backToDraft')}</Button>
        </div>
      ) : null}

      {/* `isolate`: keeps diagram-js popups under the app's dialogs, as in ProcessModelModelerPage. */}
      <main className="isolate min-h-0 flex-1">
        {opened ? (
          <DiagramCanvas
            key={`${viewing ?? 'draft'}`}
            ref={canvas}
            fileName={`${dmnKey}.dmn`}
            xml={opened.xml}
            readOnly={!canManage || viewing !== null}
            onDirtyChange={setDirty}
          />
        ) : error ? null : (
          <p role="status" className="p-6 text-sm text-muted-foreground">{t('dmnLibrary.loading')}</p>
        )}
      </main>

      {entry && dialog === 'history' ? (
        <Modal open onOpenChange={() => setDialog(null)} title={t('common.modelVersions.history')}>
          {unsaved ? <p className="text-sm text-muted-foreground">{t('dmnLibrary.saveFirst')}</p> : null}
          {entry.versions.length ? (
            <ul className="divide-y divide-border">
              {entry.versions.map((row) => (
                <li key={row.version} className="flex flex-wrap items-center justify-between gap-2 py-3">
                  <div>
                    <p className="text-sm font-medium">{t('dmnLibrary.version', { version: row.version })}</p>
                    <p className="text-xs text-muted-foreground">
                      {[row.published_at && new Date(row.published_at).toLocaleString(formatLocale()), row.published_by]
                        .filter(Boolean).join(' · ')}
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <Button
                      type="button" variant="outline" size="sm" disabled={unsaved || busy !== null}
                      onClick={() => void showVersion(row.version)}
                    >
                      {t('dmnLibrary.view')}
                    </Button>
                    {canManage ? (
                      <Button
                        type="button" variant="outline" size="sm" disabled={unsaved || busy !== null}
                        onClick={() => { setDialog(null); setRestoring(row.version); }}
                      >
                        {t('common.modelVersions.restore')}
                      </Button>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-muted-foreground">{t('dmnLibrary.noVersions')}</p>}
        </Modal>
      ) : null}

      {entry && dialog === 'usage' ? (
        <Modal open onOpenChange={() => setDialog(null)} title={t('dmnLibrary.usedByTitle')}>
          {usedBy.length ? (
            <>
              {canManage ? <p className="text-sm text-muted-foreground">{t('dmnLibrary.inUse')}</p> : null}
              <ul className="divide-y divide-border">
                {usedBy.map((model) => (
                  <li key={model.process_model_id} className="py-3 text-sm">
                    <Link
                      className="font-medium text-info"
                      to={`/processes/${encodeProcessModelId(model.process_model_id)}${
                        tenantId ? `?tenantId=${encodeURIComponent(tenantId)}` : ''}`}
                    >
                      {model.display_name}
                    </Link>
                    <p className="text-xs text-muted-foreground">
                      {[
                        model.draft_versions.length
                          && t('dmnLibrary.usedByDraft', { versions: versionNames(model.draft_versions) }),
                        model.published_versions.length
                          && t('dmnLibrary.usedByPublished', { versions: versionNames(model.published_versions) }),
                      ].filter(Boolean).join(' · ')}
                    </p>
                  </li>
                ))}
              </ul>
            </>
          ) : <p className="text-sm text-muted-foreground">{t('dmnLibrary.usedByNone')}</p>}
        </Modal>
      ) : null}

      {entry && dialog === 'details' ? (
        <DmnDetailsDialog
          entry={entry}
          onClose={() => setDialog(null)}
          onSubmit={async ({ display_name, description }) => {
            setEntry(await updateDmn(entry, { display_name, description }, tenantId));
            setDialog(null);
          }}
        />
      ) : null}

      <ConfirmDialog
        open={dialog === 'delete'}
        onOpenChange={(open) => { if (!open) setDialog(null); }}
        title={t('dmnLibrary.deleteTitle', { name: entry?.display_name ?? dmnKey })}
        description={t('dmnLibrary.deleteDescription')}
        confirmLabel={t('common.delete')}
        onConfirm={() => void run('other', async () => {
          await deleteDmn(dmnKey, tenantId);
          allowLeave.current = true;
          navigate('/dmn-library');
        })}
      />
      <ConfirmDialog
        open={restoring !== null}
        onOpenChange={(open) => { if (!open) setRestoring(null); }}
        title={t('dmnLibrary.restoreTitle', { version: restoring ?? '' })}
        description={t('dmnLibrary.restoreDescription')}
        confirmLabel={t('common.modelVersions.restore')}
        onConfirm={() => void run('other', async () => {
          if (!entry || restoring === null) return;
          const restored = await restoreDmn(entry, restoring, tenantId);
          setEntry(restored);
          setOpened({ xml: restored.dmn_xml, version: null });
        })}
      />
      <UnsavedChangesDialog
        open={leaveTo !== null}
        onStay={() => setLeaveTo(null)}
        onLeave={() => {
          allowLeave.current = true;
          if (leaveTo) navigate(leaveTo);
        }}
      />
    </div>
  );
}
