// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useTranslation } from 'react-i18next';
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom';

import { getCurrentUser, logout } from '@/lib/auth';
import { clearListState, tenantSwitchDestination } from '@/lib/listState';
import { useActiveTenant, useCapabilities, useTenantRegistry } from '@/components/session/hooks';
import { Sidebar } from './Sidebar';
import { Button } from '@/components/ui/button';

/**
 * Shared chrome: Sidebar + tenant/logout wiring + `<Outlet />` for page content.
 *
 * Layout only. Session state lives in `SessionProvider` (mounted above this in
 * App.tsx); pages read it through `useActiveTenant` / `useCapabilities` /
 * `useTenantRegistry`. AppShell reads the same hooks purely to drive the sidebar
 * chrome — it no longer provides an outlet context.
 */
export function AppShell() {
  const { t } = useTranslation();
  const user = getCurrentUser();
  const { selectedTenantId, isSuperAdmin: superAdmin, setSelectedTenant } = useActiveTenant();
  const {
    canReadSecrets,
    canReadNamedValues,
    canReadConnectors,
    canSubmitTaskReviews,
    canReadTaskReview,
    canReadMcpConnection,
    canReadMcpTools,
    canReadMessages,
    canReadNatsMonitoring,
    canReadCeleryMonitoring,
    canReadTemplates,
    canReadDmnLibrary,
    canAccessTenantManagement,
    canReadProcesses,
    canReadProcessInstances,
    canReadNatsApiKeys,
    status,
    loadError,
    retryPermissions,
  } = useCapabilities();
  // The inbox (and its nav item) needs its GET grant; a single task also opens
  // with submit alone, e.g. an editor's own task from the instance page.
  // One segment plus optional trailing slashes, as the router matches
  // task-review/:taskId; '/task-review//' is the inbox.
  const canOpenTaskReview = canSubmitTaskReviews || canReadTaskReview;
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  // Start remembered lists from defaults while preserving detail-page navigation state.
  const onTenantChange = (tenantId: string | null) => {
    setSelectedTenant(tenantId);
    clearListState();
    navigate(tenantSwitchDestination(pathname, search), { replace: true });
    window.scrollTo(0, 0);
  };
  // NATS page, event history included, follows the broker-monitoring grant (super-admin only).
  const canUseNats = canReadNatsMonitoring;
  const routePermission = /^\/task-review\/[^/]+\/*$/.test(pathname)
    ? canOpenTaskReview
    : pathname.startsWith('/task-review')
      ? canReadTaskReview
    : pathname.startsWith('/tenant-management')
      ? canAccessTenantManagement
    : pathname.startsWith('/messages')
      ? canReadMessages
    : pathname.startsWith('/system/nats')
      ? canUseNats
    : pathname.startsWith('/system/celery')
      ? canReadCeleryMonitoring
    : pathname.startsWith('/mcp-connection')
      ? canReadMcpConnection
    : pathname.startsWith('/mcp-tools')
      ? canReadMcpTools
    : pathname.startsWith('/connectors')
      ? canReadConnectors
    : pathname.startsWith('/api-keys')
      ? canReadNatsApiKeys
      // Named-value pages own their denial state, including direct links.
      : pathname === '/configuration/named-values' || pathname.startsWith('/configuration/named-values/')
        ? true
        : pathname === '/configuration'
          ? true
          : pathname === '/configuration/nats'
          ? canReadSecrets && canReadNamedValues
          : pathname.startsWith('/configuration/secrets')
          ? canReadSecrets
        : pathname.startsWith('/templates')
          ? canReadTemplates
        : pathname.startsWith('/dmn-library')
          ? canReadDmnLibrary
          : pathname.startsWith('/process-instances')
            ? canReadProcessInstances
            : pathname.startsWith('/processes')
              ? canReadProcesses
              : true;
  const { tenants, organizationMemberships, activeTenantLabel } = useTenantRegistry();

  const userLabel = user?.username ?? user?.email ?? t('shell.profile.unknownUser');
  const tenantOptions =
    selectedTenantId && !tenants.some((t) => t.id === selectedTenantId)
      ? [{ id: selectedTenantId, name: selectedTenantId }, ...tenants]
      : tenants;

  if (status === 'loading') return <p role="status">{t('shell.permissions.loading')}</p>;
  if (status === 'error') return (
    <div className="space-y-4 p-6">
      <p role="alert">{loadError ?? t('shell.permissions.loadFailed')}</p>
      <Button type="button" onClick={retryPermissions}>{t('shell.network.retry')}</Button>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <Sidebar
        showProcesses={canReadProcesses}
        showProcessInstances={canReadProcessInstances}
        showTaskReview={canReadTaskReview}
        showSystem={canReadCeleryMonitoring || canUseNats}
        showCeleryMonitoring={canReadCeleryMonitoring}
        showNatsMonitoring={canUseNats}
        showTenantSelector={superAdmin}
        selectedTenantId={selectedTenantId}
        onTenantChange={onTenantChange}
        tenants={tenantOptions}
        activeTenantLabel={activeTenantLabel}
        organizations={organizationMemberships}
        onLogout={logout}
        userLabel={userLabel}
        showNamedValues={canReadNamedValues}
        showConnectors={canReadConnectors}
        showSetup={canReadNamedValues || canReadConnectors || canReadTemplates || canReadDmnLibrary || canReadNatsApiKeys}
        showTemplates={canReadTemplates}
        showDmnLibrary={canReadDmnLibrary}
        showApiKeys={canReadNatsApiKeys}
        showMcpConnection={canReadMcpConnection}
        showMcpTools={canReadMcpTools}
        showMessages={canReadMessages}
        showTenantsNav={superAdmin}
        showTenantManagement={canAccessTenantManagement && !superAdmin}
      />
      {routePermission ? <Outlet /> : <Navigate to="/" replace />}
    </div>
  );
}
