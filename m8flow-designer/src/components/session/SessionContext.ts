// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { createContext } from 'react';

import type { TenantSummary } from '@/lib/api';
import type { OrganizationMembership } from '@/lib/auth';

/**
 * The active-tenant rule, owned in one place. Two tenant notions live here and
 * are named separately on purpose (see .scratch/use-active-tenant-seam):
 * `activeTenantId` is the backend-authoritative cookie (finalization);
 * `scopedTenantId`/`selectedTenantId` are the super-admin sidebar view filter
 * (localStorage). localStorage can never open the cookie gate — keeping the
 * two named apart is what structurally protects that invariant.
 */
export type ActiveTenant = {
  /** Cookie-authoritative finalized tenant (`getSelectedTenantId()`). */
  activeTenantId: string | null;
  /** Super-admin sidebar pick (localStorage); `null` means All Tenants. */
  selectedTenantId: string | null;
  /** What page data fetches scope by: `superAdmin ? selectedTenantId : null`. */
  scopedTenantId: string | null;
  isSuperAdmin: boolean;
  /** Super-admin "pick a tenant to view" gate: `isSuperAdmin && !scopedTenantId`.
   * Reads are NOT gated on this any more — under All Tenants a super-admin
   * browses cross-tenant. Kept for surfaces that still need a concrete tenant
   * (tenant management, write destination pickers). */
  needsTenant: boolean;
  /** Write gate: a create/update must land in exactly one tenant, so buttons
   * stay disabled under All Tenants even though the page itself renders. */
  needsTenantForWrite: boolean;
  /** Sidebar writer: persists to localStorage and updates state. Super-admin only. */
  setSelectedTenant: (tenantId: string | null) => void;
};

/** UI capability flags (camelCase mirror of the backend `Capabilities`). */
export type CapabilityFlags = {
  status?: 'loading' | 'ready' | 'error';
  loadError?: string | null;
  retryPermissions?: () => void;
  canStartProcesses: boolean;
  canReviewTasks: boolean;
  /** May open the Task Review inbox (permissions-check GET /m8flow/task-review-access).
   * True for super-admin monitoring; working a task still needs canReviewTasks. */
  canReadTaskReview: boolean;
  canReadHomeTaskCount: boolean;
  canReadProcesses: boolean;
  /** `permissions-check` GET on `/process-instances/for-me`: at least one's own instances. */
  canReadProcessInstances: boolean;
  /** `permissions-check` GET on `/process-instances`: every user's instances and run
   * metrics. False for submitters, who see only instances they started. */
  canReadAllProcessInstances: boolean;
  /** `permissions-check` GET on `/process-model-files/{id}`: BPMN/form files, script
   * unit tests, the instance diagram and the model identifier. */
  canReadProcessModelFiles: boolean;
  canManageProcesses: boolean;
  canManageProcessModels: boolean;
  canReadSecrets: boolean;
  canManageSecrets: boolean;
  canReadNamedValues: boolean;
  canReadNamedValueItems: boolean;
  canCreateNamedValues: boolean;
  canUpdateNamedValues: boolean;
  canDeleteNamedValues: boolean;
  canReadConnectors: boolean;
  canReadMcpConnection: boolean;
  /** `permissions-check` GET on `/m8flow/mcp-tools` (tenant-admin, super-admin). */
  canReadMcpTools: boolean;
  /** `permissions-check` POST on `/m8flow/mcp-tools/execute`: the Try it panel. */
  canExecuteMcpTools: boolean;
  canReadMessages: boolean;
  canReadNatsMonitoring: boolean;
  /** `permissions-check` GET on `/m8flow/celery/overview` (super-admin only). */
  canReadCeleryMonitoring: boolean;
  /** `permissions-check` POST on `/m8flow/celery/control/revoke`: Celery control actions (super-admin only). */
  canManageCelery: boolean;
  canReadTemplates: boolean;
  canManageConnectorProfiles: boolean;
  canManageTenant: boolean;
  /** Deployment switch from /m8flow/capabilities, not a permission: every
   * decision of every DMN file may be chosen in a Business Rule Task. */
  decisionRegistryEnabled?: boolean;
  canAccessTenantManagement: boolean;
  /** `permissions-check` GET on `/m8flow/nats-tokens` (tenant-admin, super-admin). */
  canReadNatsApiKeys: boolean;
  /** `permissions-check` POST on `/m8flow/nats-tokens`: create and revoke. */
  canManageNatsApiKeys: boolean;
  /** Operation-specific UI hints from POST /permissions-check. */
  canReadDmnLibrary: boolean;
  canManageDmnLibrary: boolean;
  canCreateProcessModels: boolean;
  canDeleteProcessModels: boolean;
  canCreateProcessGroups: boolean;
  canUpdateProcessGroups: boolean;
  canDeleteProcessGroups: boolean;
  canCopyProcessModels: boolean;
  canRunProcessModelTests: boolean;
  canCreateScriptUnitTests: boolean;
  canRunScriptUnitTests: boolean;
  canCreateProcessModelFiles: boolean;
  canUpdateProcessModelFiles: boolean;
  canDeleteProcessModelFiles: boolean;
  canSuspendProcessInstances: boolean;
  canResumeProcessInstances: boolean;
  canTerminateProcessInstances: boolean;
  canCancelProcessInstances: boolean;
  canRetryProcessInstances: boolean;
  canDeleteProcessInstances: boolean;
  canCreateTemplates: boolean;
  canImportTemplates: boolean;
  canUpdateTemplates: boolean;
  canDeleteTemplates: boolean;
  canRestoreTemplates: boolean;
  canUpdateTemplateFiles: boolean;
  canDeleteTemplateFiles: boolean;
  canCreateProcessModelsFromTemplates: boolean;
  canCreateConnectorProfiles: boolean;
  canUpdateConnectorProfiles: boolean;
  canDeleteConnectorProfiles: boolean;
  canCreateSecrets: boolean;
  canUpdateSecrets: boolean;
  canDeleteSecrets: boolean;
  canCreateTenants: boolean;
  canUpdateTenants: boolean;
  canManageTenantMembers: boolean;
  canManageTenantGroups: boolean;
  canAddTenantMembers: boolean;
  canRemoveTenantMembers: boolean;
  canCreateTenantGroups: boolean;
  canUpdateTenantGroups: boolean;
  canDeleteTenantGroups: boolean;
  canUpdateTenantGroupMemberships: boolean;
  canUpdateTenantGroupRoles: boolean;
  canSubmitTaskReviews: boolean;
  canRevokeNatsApiKeys: boolean;
};

/** The tenant directory — super-admin registry rows + non-admin org display. */
export type TenantRegistry = {
  tenants: TenantSummary[];
  refreshTenants: () => void;
  organizationMemberships: OrganizationMembership[];
  activeTenantLabel: string | null;
};

export type SessionContextValue = {
  activeTenant: ActiveTenant;
  capabilities: CapabilityFlags;
  registry: TenantRegistry;
};

/**
 * `null` when read outside a `SessionProvider` — the hooks throw on that so a
 * missing provider is a loud error, not a silent undefined.
 */
export const SessionContext = createContext<SessionContextValue | null>(null);
