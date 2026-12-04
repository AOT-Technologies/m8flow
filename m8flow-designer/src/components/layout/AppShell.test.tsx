// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, Navigate, RouterProvider, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { GLOBAL_TENANT_STORAGE_KEY } from '@/lib/selectedTenant';
import { NetworkError } from '@/lib/networkErrors';
import { chooseOption } from '@/test/chooseOption';
import { SessionProvider } from '@/components/session/SessionProvider';
import { AppShell } from './AppShell';
import { NamedValuesGate } from '@/pages/configuration/NamedValuesGate';
import { LIST_QUERY_KEYS, useListParams, useRestoreScroll } from '@/lib/listState';

function ListOutlet() {
  useListParams({ keys: LIST_QUERY_KEYS['/processes'] });
  useRestoreScroll(true);
  const { search } = useLocation();
  return <div>processes-outlet<output data-testid="list-query">{search}</output></div>;
}

function DetailOutlet() {
  const { pathname, search } = useLocation();
  return <output data-testid="detail-location">{pathname}{search}</output>;
}

const mockGetCurrentUser = vi.fn();
const mockLogout = vi.fn();
const mockIsSuperAdmin = vi.fn();
// Explicit generic (rather than inferring the mock's type from its default
// implementation) so the declared *type* accepts the optional arg both call
// sites below actually pass (the forwarding shim a few lines down and the
// `mockImplementation` override further below), without needing an unused
// parameter in the default no-op implementation itself. The real
// `getActiveTenantDisplayLabel` takes one `OrganizationMembership[]` param,
// so a zero-arg mock signature was always a mismatch; `unknown` here
// (rather than importing that type) keeps the fixtures below free to pass
// loosely-shaped test data.
const mockGetActiveTenantDisplayLabel = vi.fn<(extra?: unknown) => string | null>(() => null);
const mockGetSelectedTenantId = vi.fn<() => string | null>(() => null);
const mockFetchTenants = vi.fn().mockResolvedValue([]);
const mockFetchOrganizationMemberships = vi.fn().mockResolvedValue([]);
const mockCheckPermissions = vi.fn().mockResolvedValue({
  '/process-models': { GET: true, POST: true },
  '/process-instances': { GET: true },
  '/process-instances/for-me': { GET: true },
  '/m8flow/mcp-connection': { GET: true },
  '/messages': { GET: true },
  '/m8flow/templates': { GET: true },
});

vi.mock('@/lib/auth', () => ({
  getCurrentUser: () => mockGetCurrentUser(),
  isSuperAdmin: () => mockIsSuperAdmin(),
  logout: () => mockLogout(),
  getActiveTenantDisplayLabel: (extra?: unknown) => mockGetActiveTenantDisplayLabel(extra),
  getSelectedTenantId: () => mockGetSelectedTenantId(),
}));

const mockFetchCapabilities = vi.fn().mockResolvedValue({
  can_manage_processes: false,
  can_manage_tenant: false,
});

vi.mock('@/lib/api', () => ({
  fetchTenants: (...args: unknown[]) => mockFetchTenants(...args),
  fetchCapabilities: () => mockFetchCapabilities(),
  checkPermissions: () => mockCheckPermissions(),
  fetchOrganizationMemberships: () => mockFetchOrganizationMemberships(),
}));

async function renderShell(initialPath = '/', waitForReady = true) {
  const router = createMemoryRouter(
    [
      {
        path: '/',
        element: (
          <SessionProvider>
            <AppShell />
          </SessionProvider>
        ),
        children: [
          { index: true, element: <div>home-outlet</div> },
          { path: 'processes', element: <ListOutlet /> },
          { path: 'process-instances/:instanceId', element: <DetailOutlet /> },
          { path: 'templates', element: <div>restricted-outlet</div> },
          { path: 'task-review', element: <div>restricted-outlet</div> },
          { path: 'task-review/:taskId', element: <div>task-outlet</div> },
          { path: 'connectors', element: <div>restricted-outlet</div> },
          { path: 'mcp-connection', element: <div>restricted-outlet</div> },
          { path: 'mcp-tools', element: <div>restricted-outlet</div> },
          { path: 'messages', element: <div>restricted-outlet</div> },
          { path: 'api-keys', element: <div>restricted-outlet</div> },
          { path: 'system/nats', element: <div>restricted-outlet</div> },
          { path: 'tenant-management', element: <div>tenant-management-outlet</div> },
          { path: 'configuration/secrets', element: <div>configuration-outlet</div> },
          { path: 'configuration', element: <Navigate to="/configuration/named-values" replace /> },
          { path: 'configuration/named-values', element: <NamedValuesGate title="Configuration variables"><div>named-values-outlet</div></NamedValuesGate> },
          { path: 'configuration/named-values/new', element: <NamedValuesGate title="New variable" access="create"><div>named-values-outlet</div></NamedValuesGate> },
          { path: 'configuration/named-values/:id', element: <NamedValuesGate title="Variable" access="item"><div>named-values-outlet</div></NamedValuesGate> },
          { path: 'configuration/nats', element: <div>nats-config-outlet</div> },
          {
            path: 'processes/:processModelId',
            element: <div>detail-outlet</div>,
          },
        ],
      },
    ],
    { initialEntries: [initialPath] },
  );
  const rendered = render(<RouterProvider router={router} />);
  if (waitForReady) await screen.findByRole('link', { name: 'Home' });
  return rendered;
}

describe('AppShell', () => {
  beforeEach(() => {
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  });

  it.each([
    '/configuration', '/configuration/named-values',
    '/configuration/named-values/new', '/configuration/named-values/var-1',
  ])('hides Editor navigation and shows page-level denial for %s', async (path) => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true },
      '/m8flow/named-values': { GET: false, POST: false },
      '/m8flow/named-values/{id}': { GET: false, PUT: false, DELETE: false },
    });
    await renderShell(path);
    expect(await screen.findByText('Access denied')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Configuration variables' })).not.toBeInTheDocument();
    expect(screen.queryByText('home-outlet')).not.toBeInTheDocument();
    expect(screen.queryByText('named-values-outlet')).not.toBeInTheDocument();
  });

  it('uses the backend read grant to show configuration navigation', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockCheckPermissions.mockResolvedValue({ '/m8flow/named-values': { GET: true } });
    await renderShell();
    expect(screen.getByRole('link', { name: 'Configuration variables' })).toHaveAttribute(
      'href', '/configuration/named-values',
    );
  });

  it('shows Retry for a failed permission bootstrap and restores authorized navigation', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockCheckPermissions.mockRejectedValueOnce(new NetworkError());
    await renderShell('/', false);
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to connect.');
    expect(screen.queryByRole('link', { name: 'Home' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('link', { name: 'Home' })).toBeInTheDocument();
    expect(mockCheckPermissions).toHaveBeenCalledTimes(2);
  });
  it.each(['/templates', '/task-review', '/connectors', '/mcp-connection', '/mcp-tools', '/messages', '/api-keys', '/tenant-management'])('redirects users away from unpermitted %s', async (path) => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/m8flow/mcp-connection': { GET: false },
      '/messages': { GET: false },
      '/m8flow/templates': { GET: false },
    });
    await renderShell(path);
    expect(await screen.findByText('home-outlet')).toBeInTheDocument();
    expect(screen.queryByText('restricted-outlet')).not.toBeInTheDocument();
    expect(screen.queryByText('tenant-management-outlet')).not.toBeInTheDocument();
    for (const label of ['Task Review', 'Messages', 'MCP Connection', 'MCP Tools', 'Setup', 'System']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
    expect(screen.getByRole('link', { name: 'Processes' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Process Instances' })).toBeInTheDocument();
  });

  it.each([
    ['secrets read only', { '/secrets': { GET: true } }, false],
    ['configuration variable read only', { '/m8flow/named-values': { GET: true } }, false],
    ['both', { '/secrets': { GET: true }, '/m8flow/named-values': { GET: true } }, true],
  ])('opens /configuration/nats only with secrets and configuration variable read (%s)', async (_label, grants, allowed) => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      ...grants,
    });
    await renderShell('/configuration/nats');
    if (allowed) {
      expect(await screen.findByText('nats-config-outlet')).toBeInTheDocument();
    } else {
      expect(await screen.findByText('home-outlet')).toBeInTheDocument();
      expect(screen.queryByText('nats-config-outlet')).not.toBeInTheDocument();
    }
  });

  it('hides System for tenant administrators', async () => {
    mockIsSuperAdmin.mockReturnValue(false);
    mockFetchCapabilities.mockResolvedValue({ can_manage_tenant: true });
    await renderShell();
    expect(screen.queryByText('System')).not.toBeInTheDocument();
  });

  it('shows Task Review only when the inbox read permission is granted', async () => {
    mockFetchCapabilities.mockResolvedValue({ can_review_tasks: true });
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { POST: false },
      '/m8flow/mcp-connection': { GET: false },
      '/messages': { GET: false },
      '/m8flow/templates': { GET: false },
      '/m8flow/task-review-access': { GET: true },
    });

    await renderShell('/task-review');

    expect(screen.getByRole('link', { name: 'Task Review' })).toBeInTheDocument();
    expect(screen.queryByText('Messages')).not.toBeInTheDocument();
    expect(screen.queryByText('MCP Connection')).not.toBeInTheDocument();
    expect(screen.queryByText('Setup')).not.toBeInTheDocument();
  });

  it('shows Task Review when the backend permits the inbox read even without task-work rights', async () => {
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchCapabilities.mockResolvedValue({ can_review_tasks: false });
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/m8flow/task-review-access': { GET: true },
    });

    await renderShell('/task-review');

    expect(screen.getByRole('link', { name: 'Task Review' })).toHaveAttribute('href', '/task-review');
    expect(screen.getByText('restricted-outlet')).toBeInTheDocument();
  });

  it('hides Task Review from viewers even when read-only task-list access is allowed', async () => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/tasks': { GET: true },
      '/m8flow/task-review-access': { GET: false },
    });

    await renderShell('/task-review');

    expect(await screen.findByText('home-outlet')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Task Review' })).not.toBeInTheDocument();
  });

  // The router matches trailing slashes, so '/task-review//' is the inbox too.
  it.each([
    ['/task-review', 'home-outlet'],
    ['/task-review/', 'home-outlet'],
    ['/task-review//', 'home-outlet'],
    ['/task-review/42', 'task-outlet'],
    ['/task-review/42/', 'task-outlet'],
  ])('keeps the Task Review inbox from Editors but opens a task they can submit: %s', async (path, outlet) => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/tasks': { GET: true },
      '/m8flow/task-review-access': { GET: false },
      '/m8flow/task-review-access/{id}/submit': { POST: true },
    });

    await renderShell(path);

    expect(await screen.findByText(outlet)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Task Review' })).not.toBeInTheDocument();
  });

  it('renders no page until permissions settle, so pages never act on unloaded capabilities', async () => {
    let resolvePermissions: (value: unknown) => void = () => {};
    mockCheckPermissions.mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePermissions = resolve;
      }),
    );
    const router = createMemoryRouter(
      [
        {
          path: '/',
          element: (
            <SessionProvider>
              <AppShell />
            </SessionProvider>
          ),
          children: [{ path: 'task-review/:taskId', element: <div>task-outlet</div> }],
        },
      ],
      { initialEntries: ['/task-review/42'] },
    );
    render(<RouterProvider router={router} />);

    expect(screen.getByText('Loading permissions…')).toBeInTheDocument();
    expect(screen.queryByText('task-outlet')).not.toBeInTheDocument();

    resolvePermissions({ '/m8flow/task-review-access/{id}/submit': { POST: true } });

    expect(await screen.findByText('task-outlet')).toBeInTheDocument();
  });

  it('hides MCP Connection when the backend denies its read permission', async () => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/m8flow/mcp-connection': { GET: false },
    });

    await renderShell('/');

    expect(screen.queryByText('MCP Connection')).not.toBeInTheDocument();
  });

  it('hides Setup Templates when the backend denies template read permission', async () => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: true },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/m8flow/templates': { GET: false },
    });

    await renderShell('/');

    expect(screen.queryByText('Templates')).not.toBeInTheDocument();
  });

  it('renders MCP Connection as a clickable link when the backend grants read permission', async () => {
    await renderShell('/');

    expect(screen.getByRole('link', { name: 'MCP Connection' })).toHaveAttribute(
      'href',
      '/mcp-connection',
    );
  });

  it('renders Messages as a clickable link when the backend grants read permission', async () => {
    await renderShell('/');

    expect(screen.getByRole('link', { name: 'Messages' })).toHaveAttribute('href', '/messages');
  });

  it('shows System → Celery when the backend grants Celery monitoring', async () => {
    mockIsSuperAdmin.mockReturnValue(true);
    mockCheckPermissions.mockResolvedValue({ '/m8flow/celery/overview': { GET: true } });
    await renderShell();
    expect(screen.getByText('System')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Celery' })).toHaveAttribute('href', '/system/celery');
  });

  it('hides System when the backend grants no monitor, whatever the role', async () => {
    mockIsSuperAdmin.mockReturnValue(true);
    mockCheckPermissions.mockResolvedValue({ '/m8flow/celery/overview': { GET: false } });
    await renderShell();
    expect(screen.queryByText('System')).not.toBeInTheDocument();
  });

  it('shows System → NATS only when the backend grants NATS monitoring', async () => {
    // Tenant-admin: the backend denies NATS monitoring.
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true },
      '/m8flow/nats/streams': { GET: false },
    });
    const { unmount } = await renderShell('/system/nats');
    expect(screen.queryByText('System')).not.toBeInTheDocument();
    // A direct visit is bounced home.
    expect(await screen.findByText('home-outlet')).toBeInTheDocument();
    unmount();

    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true },
      '/m8flow/nats/streams': { GET: true },
    });
    await renderShell('/system/nats');
    expect(await screen.findByRole('link', { name: 'NATS' })).toHaveAttribute('href', '/system/nats');
    expect(screen.getByText('restricted-outlet')).toBeInTheDocument();
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
    mockIsSuperAdmin.mockReturnValue(false);
    mockGetActiveTenantDisplayLabel.mockReturnValue(null);
    mockGetSelectedTenantId.mockReturnValue(null);
    mockFetchOrganizationMemberships.mockResolvedValue([]);
    mockFetchCapabilities.mockResolvedValue({
      can_manage_processes: false,
      can_read_secrets: false,
      can_manage_secrets: false,
      can_read_connectors: false,
      can_manage_connector_profiles: false,
      can_manage_tenant: false,
    });
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: true },
      '/process-instances': { GET: true },
      '/process-instances/for-me': { GET: true },
      '/m8flow/mcp-connection': { GET: true },
      '/messages': { GET: true },
      '/secrets': { GET: true },
      '/m8flow/connectors-grouped': { GET: true },
      '/m8flow/templates': { GET: true },
    });
    try {
      localStorage.clear();
    } catch {
      /* ignore */
    }
  });

  it.each([
    [
      'username when both username and email are present',
      { username: 'editor', email: 'editor@example.com' },
      'editor',
    ],
    ['email when username is null', { username: null, email: 'editor@example.com' }, 'editor@example.com'],
    ['unknown user when both claims are null', { username: null, email: null }, 'unknown user'],
    ['unknown user when getCurrentUser returns null', null, 'unknown user'],
    [
      'empty username rather than falling through to email (nullish coalescing)',
      { username: '', email: 'editor@example.com' },
      '',
    ],
  ] as const)('shows %s in the Profile menu', async (_label, user, displayed) => {
    mockGetCurrentUser.mockReturnValue(user);

    await renderShell();

    fireEvent.click(screen.getByRole('button', { name: 'Profile' }));
    const identity = screen.getByRole('menu', { name: 'Profile' }).querySelector('strong');
    expect(identity).not.toBeNull();
    expect(identity?.textContent).toBe(displayed);
  });

  it('for a non-admin editor: no Tenant selector and does not fetch tenants', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockIsSuperAdmin.mockReturnValue(false);

    await renderShell();

    expect(screen.getByText('flow', { exact: false })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Home' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Processes' })).toBeInTheDocument();
    expect(screen.getByText('Process Instances')).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(mockFetchTenants).not.toHaveBeenCalled();
    expect(screen.getByText('home-outlet')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Tenants' })).not.toBeInTheDocument();
    expect(screen.queryByText('Tenants')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Tenant Management' })).not.toBeInTheDocument();
  });

  it('shows the cookie-backed active tenant badge for a non-admin editor', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockIsSuperAdmin.mockReturnValue(false);
    mockGetActiveTenantDisplayLabel.mockReturnValue('Acme Corp');
    localStorage.setItem(GLOBAL_TENANT_STORAGE_KEY, 'stale-tenant');

    await renderShell();

    expect(screen.getByTestId('nav-tenant-name')).toHaveTextContent('Acme Corp');
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(mockFetchTenants).not.toHaveBeenCalled();
  });

  it('replaces a cookie tenant id with the organization-memberships display name', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockIsSuperAdmin.mockReturnValue(false);
    mockGetActiveTenantDisplayLabel.mockImplementation((extra: unknown) => {
        const rows = Array.isArray(extra) ? extra : [];
        if (rows.length > 0) {
          const named = rows.find(
            (row) =>
              row &&
              typeof row === 'object' &&
              typeof (row as { name?: unknown }).name === 'string' &&
              (row as { name: string }).name.trim(),
          ) as { name: string } | undefined;
          return named?.name.trim() ?? null;
        }
        return '860821d8-64f9-43c4-bbdf-ef3010463d5e';
      });
    mockFetchOrganizationMemberships.mockResolvedValue([
      {
        alias: 'acme',
        id: '860821d8-64f9-43c4-bbdf-ef3010463d5e',
        name: 'Acme Corp',
      },
    ]);

    await renderShell();

    expect(await screen.findByTestId('nav-tenant-name')).toHaveTextContent('Acme Corp');
    expect(mockFetchOrganizationMemberships).toHaveBeenCalled();
  });

  it('does not show the legacy Configuration link when secrets read is granted', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'integrator', email: null });
    mockCheckPermissions.mockResolvedValue({
      '/secrets': { GET: true },
    });

    await renderShell();

    expect(screen.queryByRole('link', { name: /^Configuration$/ })).not.toBeInTheDocument();
  });

  it('hides Configuration and redirects direct URLs when secrets read is denied', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockCheckPermissions.mockResolvedValue({
      '/secrets': { GET: false },
      '/m8flow/templates': { GET: true },
    });

    await renderShell('/configuration/secrets');

    expect(await screen.findByText('home-outlet')).toBeInTheDocument();
    expect(screen.queryByText('configuration-outlet')).not.toBeInTheDocument();
    expect(screen.queryByText('Configuration')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Templates' })).toBeInTheDocument();
  });

  it('shows Setup → Connectors when capabilities allow catalog read', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });
    mockFetchCapabilities.mockResolvedValue({
      can_manage_processes: true,
      can_read_connectors: true,
      can_manage_connector_profiles: false,
    });

    await renderShell();

    expect(await screen.findByRole('link', { name: 'Connectors' })).toHaveAttribute(
      'href',
      '/connectors',
    );
  });

  it('shows Setup → API Keys only when the backend grants NATS key read', async () => {
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true, POST: false },
      '/m8flow/nats-tokens': { GET: true, POST: true },
    });

    await renderShell('/api-keys');

    expect(await screen.findByRole('link', { name: 'API Keys' })).toHaveAttribute('href', '/api-keys');
    expect(screen.getByText('restricted-outlet')).toBeInTheDocument();
  });

  it('shows Tenant Management when the backend grants its read permission', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'tenant-admin', email: null });
    mockCheckPermissions.mockResolvedValue({
      '/process-models': { GET: true },
      '/m8flow/tenant-management': { GET: true },
    });

    await renderShell();

    expect(await screen.findByRole('link', { name: 'Tenant Management' })).toHaveAttribute(
      'href',
      '/tenant-management',
    );
    expect(screen.queryByText('Tenants')).not.toBeInTheDocument();
  });

  it('for a super-admin: shows Tenant selector and fetches tenants', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);
    mockFetchCapabilities.mockResolvedValue({
      can_manage_processes: false,
      can_manage_tenant: true,
    });

    await renderShell();

    expect(await screen.findByRole('combobox', { name: /Tenant/ })).toBeInTheDocument();
    expect(mockFetchTenants).toHaveBeenCalled();
    expect(screen.queryByTestId('nav-tenant-name')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Tenants' })).toHaveAttribute('href', '/tenants');
    await waitFor(() => expect(mockFetchTenants).toHaveBeenCalled());
    await userEvent.setup().click(screen.getByRole('combobox', { name: /Tenant/ }));
    expect(await screen.findByRole('option', { name: 'Tenant One' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Tenant Management' })).not.toBeInTheDocument();
  });

  it('restores the persisted tenant on refresh', async () => {
    localStorage.setItem(GLOBAL_TENANT_STORAGE_KEY, 't1');
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);

    await renderShell();

    await waitFor(() => {
      expect(screen.getByRole('combobox', { name: /Tenant/ })).toHaveTextContent('Tenant One');
    });
  });

  it('persists tenant changes and clears All Tenants', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);

    await renderShell();

    await waitFor(() => expect(mockFetchTenants).toHaveBeenCalled());

    const select = await screen.findByRole('combobox', { name: /Tenant/ });
    await chooseOption(select, 'Tenant One');
    expect(localStorage.getItem(GLOBAL_TENANT_STORAGE_KEY)).toBe('t1');

    await chooseOption(select, 'All tenants');
    expect(localStorage.getItem(GLOBAL_TENANT_STORAGE_KEY)).toBeNull();
    expect(select).toHaveTextContent('All tenants');
  });

  it('clears remembered list queries and scroll offsets when switching tenant', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);
    sessionStorage.setItem('m8flow_list_state:q:/processes', '?search=previous&page=3');
    sessionStorage.setItem('m8flow_list_state:q:/templates', '?search=private');
    sessionStorage.setItem('m8flow_list_state:y:/processes?search=previous&page=3', '800');
    sessionStorage.setItem('unrelated', 'keep');

    await renderShell('/processes');
    await waitFor(() => expect(screen.getByTestId('list-query')).toHaveTextContent('?search=previous&page=3'));
    await chooseOption(await screen.findByRole('combobox', { name: /Tenant/ }), 'Tenant One');

    await waitFor(() => expect(screen.getByTestId('list-query')).toBeEmptyDOMElement());
    expect(Object.keys(sessionStorage).filter((key) => key.startsWith('m8flow_list_state:'))).toEqual([]);
    expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
    expect(sessionStorage.getItem('unrelated')).toBe('keep');
    sessionStorage.removeItem('unrelated');

    await userEvent.click(screen.getByRole('link', { name: 'Home' }));
    await userEvent.click(screen.getByRole('link', { name: 'Processes' }));
    expect(await screen.findByTestId('list-query')).toBeEmptyDOMElement();
  });

  it('switches tenant and clears the URL when access to sessionStorage throws', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);
    await renderShell('/processes?search=private&page=3');
    vi.spyOn(window, 'sessionStorage', 'get').mockImplementation(() => {
      throw new DOMException('Storage is blocked', 'SecurityError');
    });

    await chooseOption(await screen.findByRole('combobox', { name: /Tenant/ }), 'Tenant One');

    await waitFor(() => expect(screen.getByTestId('list-query')).toBeEmptyDOMElement());
    expect(localStorage.getItem(GLOBAL_TENANT_STORAGE_KEY)).toBe('t1');
    expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
  });

  it('preserves instance-detail task navigation when switching tenant', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'super-admin', email: null });
    mockIsSuperAdmin.mockReturnValue(true);
    mockFetchTenants.mockResolvedValue([{ id: 't1', name: 'Tenant One' }]);
    await renderShell('/process-instances/42?to_task_guid=task');

    await chooseOption(await screen.findByRole('combobox', { name: /Tenant/ }), 'Tenant One');

    expect(await screen.findByTestId('detail-location')).toHaveTextContent('/process-instances/42?to_task_guid=task');
    expect(localStorage.getItem(GLOBAL_TENANT_STORAGE_KEY)).toBe('t1');
  });

  it('calls logout from the Profile popout menu', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });

    await renderShell();
    fireEvent.click(screen.getByRole('button', { name: 'Profile' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Log out' }));

    expect(mockLogout).toHaveBeenCalledTimes(1);
  });

  it('marks Processes active on /processes and keeps Home as a live link', async () => {
    mockGetCurrentUser.mockReturnValue({ username: 'editor', email: null });

    await renderShell('/processes');

    expect(screen.getByRole('link', { name: 'Processes' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    expect(screen.getByRole('link', { name: 'Home' })).not.toHaveAttribute('aria-current');
    expect(screen.getByText('processes-outlet')).toBeInTheDocument();
  });
});
