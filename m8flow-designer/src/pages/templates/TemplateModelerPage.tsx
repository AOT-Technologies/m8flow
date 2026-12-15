// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { FolderArchive } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate, useParams } from 'react-router-dom';

import i18n from '@/i18n';
import { ApiError } from '@/lib/api';
import { downloadBlob } from '@/lib/download';
import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { exportTemplate, fetchTemplate, fetchTemplateVersions, templateErrorMessage, type Template } from '@/lib/templatesApi';
import { Breadcrumbs, type BreadcrumbLinkProps } from '@/components/library/breadcrumbs/Breadcrumbs';
import { Pill } from '@/components/library/pill/Pill';
import { Button } from '@/components/ui/button';
import { CreateProcessModelFromTemplateDialog } from './components/CreateProcessModelFromTemplateDialog';
import { TemplateDetailsPanel } from './components/TemplateDetailsPanel';
import { TemplateFileList } from './components/TemplateFileList';
import { TemplateVersionSelector } from './components/TemplateVersionSelector';
import { isActiveTenantTemplate } from './components/templateGalleryPermissions';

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
 * Template detail — identity, publish/visibility, and the file list.
 * Per-file authoring lives at `/templates/:id/modeler/:fileName`
 * (Templates to 100%).
 */
export default function TemplateModelerPage() {
  const { t } = useTranslation();
  const { templateId: templateIdParam } = useParams<{ templateId: string }>();
  const { activeTenantId, scopedTenantId, isSuperAdmin, needsTenantForWrite } = useActiveTenant();
  const { canUpdateTemplates, canCreateProcessModelsFromTemplates } = useCapabilities();
  const canCreateProcessModel = canCreateProcessModelsFromTemplates && !needsTenantForWrite;
  const navigate = useNavigate();

  const parsedId = templateIdParam ? Number(templateIdParam) : NaN;
  const validId = Number.isFinite(parsedId);

  const [template, setTemplate] = useState<Template | null>(null);
  const canManage =
    canUpdateTemplates && !isSuperAdmin && template !== null && isActiveTenantTemplate(template, activeTenantId);
  const [versions, setVersions] = useState<Template[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [loading, setLoading] = useState(validId);
  const [notFound, setNotFound] = useState(!validId);
  const [error, setError] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);

  useEffect(() => {
    if (!validId) {
      setTemplate(null);
      setLoading(false);
      return undefined;
    }

    let cancelled = false;
    setLoading(true);
    setNotFound(false);
    setError(null);

    fetchTemplate(parsedId, { includeContents: false })
      .then((tpl) => {
        if (cancelled) return;
        setTemplate(tpl);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setTemplate(null);
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
        } else {
          setError(templateErrorMessage(err, i18n.t('templates.errors.loadTemplate')));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [parsedId, validId]);

  useEffect(() => {
    if (!template?.templateKey) {
      setVersions([]);
      return undefined;
    }

    let cancelled = false;
    setVersionsLoading(true);
    fetchTemplateVersions(template.templateKey, { tenantId: scopedTenantId })
      .then((rows) => {
        if (!cancelled) setVersions(rows);
      })
      .catch(() => {
        if (!cancelled) setVersions([]);
      })
      .finally(() => {
        if (!cancelled) setVersionsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [template?.templateKey, scopedTenantId]);

  async function handleExport() {
    if (!template) return;
    const blob = await exportTemplate(template.id);
    downloadBlob(`${template.templateKey}-v${template.version}.zip`, blob);
  }

  return (
    <div className="flex min-h-screen flex-1 flex-col">
      <header className="flex flex-none items-center justify-between gap-3 border-b border-border px-6 py-3">
        <div className="flex min-w-0 items-center gap-1.5 overflow-hidden">
          <Breadcrumbs
            items={[
              { label: t('templates.title'), href: '/templates' },
              { label: template?.name ?? templateIdParam ?? '' },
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
        <Button
          type="button"
          variant="pill-outline"
          size="pill"
          onClick={() => void handleExport()}
          disabled={!template}
          className="gap-1.5"
        >
          <FolderArchive className="size-3.5" strokeWidth={2.2} />
          {t('templates.modeler.export')}
        </Button>
      </header>

      {!validId || notFound ? (
        <p className="p-6 text-sm text-muted-foreground" role="status">
          {t('templates.modeler.templateNotFound')}
        </p>
      ) : loading ? (
        <p className="p-6 text-sm text-muted-foreground" aria-busy="true">
          {t('templates.modeler.loadingTemplate')}
        </p>
      ) : error ? (
        <p className="p-6 text-sm text-destructive" role="alert">
          {error}
        </p>
      ) : template ? (
        <>
          <TemplateVersionSelector
            current={template}
            versions={versions}
            loading={versionsLoading}
            onSelect={(id) => navigate(`/templates/${id}`)}
          />
          <TemplateDetailsPanel
            template={template}
            canManage={canManage}
            canCreateProcessModel={canCreateProcessModel}
            onTemplateChange={setTemplate}
            onCreateProcessModel={() => setCreateOpen(true)}
          />
          <TemplateFileList template={template} canEdit={canManage} />
        </>
      ) : null}

      {template && createOpen ? (
        <CreateProcessModelFromTemplateDialog
          template={template}
          open
          onClose={() => setCreateOpen(false)}
          scopedTenantId={scopedTenantId}
          needsTenant={needsTenantForWrite}
          onCreated={(encodedProcessModelId) => {
            setCreateOpen(false);
            navigate(`/processes/${encodedProcessModelId}`);
          }}
        />
      ) : null}
    </div>
  );
}
