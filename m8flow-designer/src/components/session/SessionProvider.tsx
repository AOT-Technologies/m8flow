// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { checkPermissions, fetchCapabilities, fetchOrganizationMemberships, fetchTenants, type TenantSummary } from '@/lib/api';
import {
  getActiveTenantDisplayLabel,
  getSelectedTenantId,
  isSuperAdmin,
  type OrganizationMembership,
} from '@/lib/auth';
import { persistTenantId, readPersistedTenantId } from '@/lib/selectedTenant';
import { isNetworkFailure, NetworkError } from '@/lib/networkErrors';
import { useOnline } from '@/lib/useOnline';
import { SessionContext, type SessionContextValue } from './SessionContext';
import { buildPermissionCheckRequest, hasPermission } from './permissionCheckTargets';

const NO_OPERATION_PERMISSIONS = {
  canReadDmnLibrary: false,
  canManageDmnLibrary: false,
  canCreateProcessModels: false,
  canDeleteProcessModels: false,
  canCreateProcessGroups: false,
  canUpdateProcessGroups: false,
  canDeleteProcessGroups: false,
  canCopyProcessModels: false,
  canRunProcessModelTests: false,
  canCreateScriptUnitTests: false,
  canRunScriptUnitTests: false,
  canCreateProcessModelFiles: false,
  canUpdateProcessModelFiles: false,
  canDeleteProcessModelFiles: false,
  canSuspendProcessInstances: false,
  canResumeProcessInstances: false,
  canTerminateProcessInstances: false,
  canCancelProcessInstances: false,
  canRetryProcessInstances: false,
  canDeleteProcessInstances: false,
  canCreateTemplates: false,
  canImportTemplates: false,
  canUpdateTemplates: false,
  canDeleteTemplates: false,
  canRestoreTemplates: false,
  canUpdateTemplateFiles: false,
  canDeleteTemplateFiles: false,
  canCreateProcessModelsFromTemplates: false,
  canCreateConnectorProfiles: false,
  canUpdateConnectorProfiles: false,
  canDeleteConnectorProfiles: false,
  canCreateSecrets: false,
  canUpdateSecrets: false,
  canDeleteSecrets: false,
  canCreateNamedValues: false,
  canUpdateNamedValues: false,
  canDeleteNamedValues: false,
  canCreateTenants: false,
  canUpdateTenants: false,
  canManageTenantMembers: false,
  canManageTenantGroups: false,
  canAddTenantMembers: false,
  canRemoveTenantMembers: false,
  canCreateTenantGroups: false,
  canUpdateTenantGroups: false,
  canDeleteTenantGroups: false,
  canUpdateTenantGroupMemberships: false,
  canUpdateTenantGroupRoles: false,
  canSubmitTaskReviews: false,
  canReadHomeTaskCount: false,
  canRevokeNatsApiKeys: false,
  canReadAllProcessInstances: false,
  canReadProcessModelFiles: false,
};

/**
 * Single source of session truth: capabilities, the tenant registry, and the
 * active-tenant rule. One bootstrap (three fetches + the cookie) fanned out
 * through the `useActiveTenant` / `useCapabilities` / `useTenantRegistry`
 * hooks — the extraction of what AppShell's outlet context used to carry.
 *
 * Mounted above AppShell (`<SessionProvider><AppShell/></SessionProvider>`) so
 * AppShell and every routed page can read the hooks.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const superAdmin = isSuperAdmin();

  const [selectedTenantId, setSelectedTenantIdState] = useState<string | null>(
    () => readPersistedTenantId(),
  );

  const [canManageProcesses, setCanManageProcesses] = useState(false);
  const [canManageProcessModels, setCanManageProcessModels] = useState(false);
  const [canStartProcesses, setCanStartProcesses] = useState(false);
  const [canReviewTasks, setCanReviewTasks] = useState(false);
  const [canReadTaskReview, setCanReadTaskReview] = useState(false);
  const [canReadProcesses, setCanReadProcesses] = useState(false);
  const [canReadProcessInstances, setCanReadProcessInstances] = useState(false);
  const [capabilityStatus, setCapabilityStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [capabilityError, setCapabilityError] = useState<string | null>(null);
  const [permissionsReloadKey, setPermissionsReloadKey] = useState(0);
  const [organizationsReloadKey, setOrganizationsReloadKey] = useState(0);
  const [tenantsReloadKey, setTenantsReloadKey] = useState(0);
  const failedReads = useRef({ permissions: false, tenants: false, organizations: false });
  const online = useOnline();
  const wasOnline = useRef(online);
  const retryPermissions = useCallback(() => {
    failedReads.current.permissions = false;
    setCapabilityError(null);
    setCapabilityStatus('loading');
    setPermissionsReloadKey((key) => key + 1);
  }, []);
  const [canReadSecrets, setCanReadSecrets] = useState(false);
  const [canManageSecrets, setCanManageSecrets] = useState(false);
  const [canReadNamedValues, setCanReadNamedValues] = useState(false);
  const [canReadNamedValueItems, setCanReadNamedValueItems] = useState(false);
  const [canReadConnectors, setCanReadConnectors] = useState(false);
  const [canReadMcpConnection, setCanReadMcpConnection] = useState(false);
  const [canReadMcpTools, setCanReadMcpTools] = useState(false);
  const [canExecuteMcpTools, setCanExecuteMcpTools] = useState(false);
  const [canReadMessages, setCanReadMessages] = useState(false);
  const [canReadNatsMonitoring, setCanReadNatsMonitoring] = useState(false);
  const [canReadCeleryMonitoring, setCanReadCeleryMonitoring] = useState(false);
  const [canManageCelery, setCanManageCelery] = useState(false);
  const [canReadTemplates, setCanReadTemplates] = useState(false);
  const [canManageConnectorProfiles, setCanManageConnectorProfiles] = useState(false);
  const [canManageTenant, setCanManageTenant] = useState(false);
  const [decisionRegistryEnabled, setDecisionRegistryEnabled] = useState(false);
  const [canAccessTenantManagement, setCanAccessTenantManagement] = useState(false);
  const [canReadNatsApiKeys, setCanReadNatsApiKeys] = useState(false);
  const [canManageNatsApiKeys, setCanManageNatsApiKeys] = useState(false);
  const [operationPermissions, setOperationPermissions] = useState(NO_OPERATION_PERMISSIONS);

  const [tenants, setTenants] = useState<TenantSummary[]>([]);
  const [organizationMemberships, setOrganizationMemberships] = useState<OrganizationMembership[]>([]);
  const [activeTenantLabel, setActiveTenantLabel] = useState<string | null>(() =>
    superAdmin ? null : getActiveTenantDisplayLabel(),
  );

  useEffect(() => {
    let cancelled = false;
    failedReads.current.permissions = false;
    Promise.all([
      fetchCapabilities(),
      checkPermissions({
        ...buildPermissionCheckRequest(),
        '/m8flow/mcp-connection': ['GET'],
        '/m8flow/mcp-tools': ['GET'],
        '/m8flow/mcp-tools/execute': ['POST'],
      }),
    ])
      .then(([caps, permissions]) => {
        if (!cancelled) {
          const processWrites = Boolean(permissions['/process-models']?.POST);
          setCanReadProcesses(hasPermission(permissions, 'readProcessModels'));
          setCanReadProcessInstances(hasPermission(permissions, 'readProcessInstances'));
          setCanReadMcpConnection(hasPermission(permissions, 'readMcpConnection'));
          setCanReadMessages(hasPermission(permissions, 'readMessages'));
          setCanReadNatsMonitoring(hasPermission(permissions, 'readNatsMonitoring'));
          setCanReadCeleryMonitoring(hasPermission(permissions, 'readCeleryMonitoring'));
          setCanManageCelery(hasPermission(permissions, 'manageCelery'));
          setCanReadTemplates(hasPermission(permissions, 'readTemplates'));
          setCanReadTaskReview(hasPermission(permissions, 'readTaskReview'));
          setCanReadMcpTools(Boolean(permissions['/m8flow/mcp-tools']?.GET));
          setCanExecuteMcpTools(Boolean(permissions['/m8flow/mcp-tools/execute']?.POST));
          setCanManageProcesses(processWrites && Boolean(caps.can_manage_processes));
          setCanManageProcessModels(Boolean(permissions['/process-models']?.PUT));
          setCanStartProcesses(Boolean(permissions['/process-instances']?.POST));
          setCanReviewTasks(Boolean(caps.can_review_tasks));
          setCapabilityError(null);
          setCapabilityStatus('ready');
          setCanReadSecrets(Boolean(permissions['/secrets']?.GET));
          setCanManageSecrets(Boolean(caps.can_manage_secrets));
          setCanReadNamedValues(hasPermission(permissions, 'readNamedValues'));
          setCanReadNamedValueItems(hasPermission(permissions, 'readNamedValueItems'));
          setCanReadConnectors(Boolean(permissions['/m8flow/connectors-grouped']?.GET));
          setCanManageConnectorProfiles(Boolean(caps.can_manage_connector_profiles));
          setCanManageTenant(Boolean(caps.can_manage_tenant));
          setDecisionRegistryEnabled(Boolean(caps.decision_registry_enabled));
          setCanAccessTenantManagement(hasPermission(permissions, 'readTenantManagement'));
          setCanReadNatsApiKeys(hasPermission(permissions, 'readNatsApiKeys'));
          setCanManageNatsApiKeys(hasPermission(permissions, 'createNatsApiKeys'));
          setOperationPermissions({
            canReadDmnLibrary: hasPermission(permissions, 'readDmnLibrary'),
            canManageDmnLibrary: hasPermission(permissions, 'manageDmnLibrary'),
            canCreateProcessModels: Boolean(permissions['/process-models']?.POST),
            canDeleteProcessModels: Boolean(permissions['/process-models/capability-check']?.DELETE),
            canCreateProcessGroups: Boolean(permissions['/process-groups']?.POST),
            canUpdateProcessGroups: Boolean(permissions['/process-groups/{id}']?.PUT),
            canDeleteProcessGroups: Boolean(permissions['/process-groups/{id}']?.DELETE),
            canCopyProcessModels: Boolean(permissions['/process-models/{id}/copy']?.POST),
            canRunProcessModelTests: Boolean(permissions['/process-models/{id}/tests/run']?.POST),
            canCreateScriptUnitTests: Boolean(permissions['/process-models/{id}/script-unit-tests']?.POST),
            canRunScriptUnitTests: Boolean(permissions['/process-models/{id}/script-unit-tests/run']?.POST),
            canCreateProcessModelFiles: Boolean(permissions['/process-models/{id}/files']?.POST),
            canUpdateProcessModelFiles: Boolean(permissions['/process-models/{id}/files/{file}']?.PUT),
            canDeleteProcessModelFiles: Boolean(permissions['/process-models/{id}/files/{file}']?.DELETE),
            canSuspendProcessInstances: Boolean(permissions['/process-instances/{id}/suspend']?.POST),
            canResumeProcessInstances: Boolean(permissions['/process-instances/{id}/resume']?.POST),
            canRetryProcessInstances: Boolean(permissions['/process-instances/{id}/retry']?.POST),
            canTerminateProcessInstances: Boolean(permissions['/process-instances/{id}/terminate']?.POST),
            canCancelProcessInstances: Boolean(permissions['/process-instances/{id}/cancel']?.POST),
            canDeleteProcessInstances: Boolean(permissions['/process-instances/{id}']?.DELETE),
            canCreateTemplates: Boolean(permissions['/m8flow/templates']?.POST),
            canImportTemplates: Boolean(permissions['/m8flow/templates/import']?.POST),
            canUpdateTemplates: Boolean(permissions['/m8flow/templates/{id}']?.PUT),
            canDeleteTemplates: Boolean(permissions['/m8flow/templates/{id}']?.DELETE),
            canRestoreTemplates: Boolean(permissions['/m8flow/templates/{id}/restore']?.POST),
            canUpdateTemplateFiles: Boolean(permissions['/m8flow/templates/{id}/files/{file}']?.PUT),
            canDeleteTemplateFiles: Boolean(permissions['/m8flow/templates/{id}/files/{file}']?.DELETE),
            canCreateProcessModelsFromTemplates: Boolean(permissions['/m8flow/templates/{id}/create-process-model']?.POST),
            canCreateConnectorProfiles: Boolean(permissions['/m8flow/connector-profiles']?.POST),
            canUpdateConnectorProfiles: Boolean(permissions['/m8flow/connector-profiles/{id}']?.PUT),
            canDeleteConnectorProfiles: Boolean(permissions['/m8flow/connector-profiles/{id}']?.DELETE),
            canCreateSecrets: Boolean(permissions['/secrets']?.POST),
            canUpdateSecrets: Boolean(permissions['/secrets/{key}']?.PUT),
            canDeleteSecrets: Boolean(permissions['/secrets/{key}']?.DELETE),
            canCreateNamedValues: hasPermission(permissions, 'createNamedValues'),
            canUpdateNamedValues: hasPermission(permissions, 'updateNamedValues'),
            canDeleteNamedValues: hasPermission(permissions, 'deleteNamedValues'),
            canCreateTenants: Boolean(permissions['/m8flow/tenant-realms']?.POST),
            canUpdateTenants: Boolean(permissions['/m8flow/tenants/{id}']?.PUT),
            canManageTenantMembers: Boolean(permissions['/m8flow/tenants/{id}/members']?.POST)
              || Boolean(permissions['/m8flow/tenants/{id}/members/{username}']?.DELETE),
            canManageTenantGroups: Boolean(permissions['/m8flow/tenants/{id}/groups']?.POST)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}']?.PUT)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}']?.DELETE)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/members/{username}']?.PUT)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/members/{username}']?.DELETE)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/roles/{role}']?.PUT)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/roles/{role}']?.DELETE),
            canAddTenantMembers: Boolean(permissions['/m8flow/tenants/{id}/members']?.POST),
            canRemoveTenantMembers: Boolean(permissions['/m8flow/tenants/{id}/members/{username}']?.DELETE),
            canCreateTenantGroups: Boolean(permissions['/m8flow/tenants/{id}/groups']?.POST),
            canUpdateTenantGroups: Boolean(permissions['/m8flow/tenants/{id}/groups/{group}']?.PUT),
            canDeleteTenantGroups: Boolean(permissions['/m8flow/tenants/{id}/groups/{group}']?.DELETE),
            canUpdateTenantGroupMemberships: Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/members/{username}']?.PUT)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/members/{username}']?.DELETE),
            canUpdateTenantGroupRoles: Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/roles/{role}']?.PUT)
              || Boolean(permissions['/m8flow/tenants/{id}/groups/{group}/roles/{role}']?.DELETE),
            canSubmitTaskReviews: Boolean(permissions['/m8flow/task-review-access/{id}/submit']?.POST),
            canReadHomeTaskCount: hasPermission(permissions, 'readHomeTaskCount'),
            canRevokeNatsApiKeys: Boolean(permissions['/m8flow/nats-tokens/{id}']?.DELETE),
            canReadAllProcessInstances: hasPermission(permissions, 'readAllProcessInstances'),
            canReadProcessModelFiles: hasPermission(permissions, 'readProcessModelFiles'),
          });
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          failedReads.current.permissions = isNetworkFailure(error);
          setCapabilityError(error instanceof NetworkError ? error.message : null);
          setCanManageProcesses(false);
          setCanManageProcessModels(false);
          setCanReadProcesses(false);
          setCanReadProcessInstances(false);
          setCapabilityStatus('error');
          setCanReadSecrets(false);
          setCanManageSecrets(false);
          setCanReadNamedValues(false);
          setCanReadNamedValueItems(false);
          setCanReadConnectors(false);
          setCanReadMcpConnection(false);
          setCanReadMcpTools(false);
          setCanExecuteMcpTools(false);
          setCanReadMessages(false);
          setCanReadNatsMonitoring(false);
          setCanReadCeleryMonitoring(false);
          setCanManageCelery(false);
          setCanReadTemplates(false);
          setCanReadTaskReview(false);
          setCanManageConnectorProfiles(false);
          setCanManageTenant(false);
          setDecisionRegistryEnabled(false);
          setCanAccessTenantManagement(false);
          setCanReadNatsApiKeys(false);
          setCanManageNatsApiKeys(false);
          setOperationPermissions(NO_OPERATION_PERMISSIONS);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [permissionsReloadKey]);

  useEffect(() => {
    if (!superAdmin) {
      return;
    }
    let cancelled = false;
    failedReads.current.tenants = false;
    fetchTenants()
      .then((rows) => {
        if (!cancelled) {
          setTenants(rows.map((row) => ({ id: row.id, name: row.name || row.id })));
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          failedReads.current.tenants = isNetworkFailure(error);
          setTenants([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [superAdmin, tenantsReloadKey]);

  useEffect(() => {
    if (superAdmin) {
      setActiveTenantLabel(null);
      setOrganizationMemberships([]);
      return;
    }
    setActiveTenantLabel(getActiveTenantDisplayLabel());
    let cancelled = false;
    failedReads.current.organizations = false;
    fetchOrganizationMemberships()
      .then((rows) => {
        if (!cancelled) {
          setActiveTenantLabel(getActiveTenantDisplayLabel(rows));
          setOrganizationMemberships(rows);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          failedReads.current.organizations = isNetworkFailure(error);
          setActiveTenantLabel(getActiveTenantDisplayLabel());
        }
      });
    return () => {
      cancelled = true;
    };
  }, [superAdmin, organizationsReloadKey]);

  // Only failed bootstrap reads are retried. Reconnection never remounts the
  // shell, refreshes a loaded form, or replays a user's write operation.
  useEffect(() => {
    const reconnected = !wasOnline.current && online;
    wasOnline.current = online;
    if (!reconnected) return;
    if (failedReads.current.permissions) retryPermissions();
    if (failedReads.current.tenants) {
      failedReads.current.tenants = false;
      setTenantsReloadKey((key) => key + 1);
    }
    if (failedReads.current.organizations) {
      failedReads.current.organizations = false;
      setOrganizationsReloadKey((key) => key + 1);
    }
  }, [online, retryPermissions]);

  const setSelectedTenant = useCallback((tenantId: string | null) => {
    persistTenantId(tenantId);
    setSelectedTenantIdState(tenantId);
  }, []);

  const refreshTenants = useCallback(() => setTenantsReloadKey((key) => key + 1), []);

  const scopedTenantId = superAdmin ? selectedTenantId : null;

  const value = useMemo<SessionContextValue>(
    () => ({
      activeTenant: {
        activeTenantId: getSelectedTenantId(),
        selectedTenantId,
        scopedTenantId,
        isSuperAdmin: superAdmin,
        needsTenant: superAdmin && !scopedTenantId,
        needsTenantForWrite: superAdmin && !scopedTenantId,
        setSelectedTenant,
      },
      capabilities: {
        status: capabilityStatus,
        loadError: capabilityError,
        retryPermissions,
        canStartProcesses,
        canReviewTasks,
        canReadTaskReview,
        canReadProcesses,
        canReadProcessInstances,
        canManageProcesses,
        canManageProcessModels,
        canReadSecrets,
        canManageSecrets,
        canReadNamedValues,
        canReadNamedValueItems,
        canReadConnectors,
        canReadMcpConnection,
        canReadMcpTools,
        canExecuteMcpTools,
        canReadMessages,
        canReadNatsMonitoring,
        canReadCeleryMonitoring,
        canManageCelery,
        canReadTemplates,
        canManageConnectorProfiles,
        canManageTenant,
        decisionRegistryEnabled,
        canAccessTenantManagement,
        canReadNatsApiKeys,
        canManageNatsApiKeys,
        ...operationPermissions,
      },
      registry: {
        tenants,
        refreshTenants,
        organizationMemberships,
        activeTenantLabel,
      },
    }),
    [
      selectedTenantId,
      scopedTenantId,
      superAdmin,
      setSelectedTenant,
      canManageProcesses,
      canManageProcessModels,
      capabilityStatus,
      capabilityError,
      retryPermissions,
      canStartProcesses,
      canReviewTasks,
      canReadTaskReview,
      canReadProcesses,
      canReadProcessInstances,
      canReadSecrets,
      canManageSecrets,
      canReadNamedValues,
      canReadNamedValueItems,
      canReadConnectors,
      canReadMcpConnection,
      canReadMcpTools,
      canExecuteMcpTools,
      canReadMessages,
      canReadNatsMonitoring,
      canReadCeleryMonitoring,
      canManageCelery,
      canReadTemplates,
      canManageConnectorProfiles,
      canManageTenant,
      decisionRegistryEnabled,
      canAccessTenantManagement,
      canReadNatsApiKeys,
      canManageNatsApiKeys,
      operationPermissions,
      tenants,
      refreshTenants,
      organizationMemberships,
      activeTenantLabel,
    ],
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
