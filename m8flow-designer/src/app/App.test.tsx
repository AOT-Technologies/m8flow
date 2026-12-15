// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { act, fireEvent, render, screen } from '@testing-library/react';
import { StrictMode, type ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import App, { appRoutes } from './App';

const mockShouldShowTenantSelectionGate = vi.fn();

vi.mock('@/lib/auth', () => ({
  shouldShowTenantSelectionGate: (pathname: string) => mockShouldShowTenantSelectionGate(pathname),
  getCurrentUser: () => ({ username: 'editor', email: null }),
  isSuperAdmin: () => false,
  logout: () => undefined,
}));

vi.mock('@/pages/tenant-select/TenantSelectPage', () => ({
  default: () => <div>tenant-gate</div>,
}));

vi.mock('@/pages/accept-invitation/AcceptInvitationPage', () => ({
  default: () => <div>accept-invitation</div>,
}));

// This suite tests routing + the tenant-selection gate, not session state.
// Stub the provider to a passthrough (like the AppShell stub below) so its
// bootstrap fetches don't run here — SessionProvider has its own unit tests.
vi.mock('@/components/session/SessionProvider', () => ({
  SessionProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

vi.mock('@/components/layout/AppShell', async () => {
  const { Outlet } = await import('react-router-dom');
  return {
    AppShell: () => (
      <div>
        <div>app-shell</div>
        <Outlet />
      </div>
    ),
  };
});

vi.mock('@/pages/home/HomePage', () => ({
  default: () => <div>home-page<input aria-label="Home draft" defaultValue="" /></div>,
}));

vi.mock('@/pages/processes/ProcessesPage', () => ({
  default: () => <div>processes-page</div>,
}));

vi.mock('@/pages/tenants/TenantsPage', () => ({
  default: () => <div>tenants-page</div>,
}));

vi.mock('@/pages/tenant-management/TenantManagementPage', () => ({
  default: () => <div>tenant-management-page</div>,
}));

vi.mock('@/pages/configuration/SecretListPage', () => ({
  default: () => <div>secrets-list-page</div>,
}));

vi.mock('@/pages/configuration/NamedValuesPage', () => ({
  default: () => <div>configuration-variables-page</div>,
}));

vi.mock('@/pages/connectors/ConnectorsPage', () => ({
  default: () => <div>connectors-page</div>,
}));

vi.mock('@/pages/mcp-connection/McpConnectionPage', () => ({
  default: () => <div>mcp-connection-page</div>,
}));

vi.mock('@/pages/messages/MessagesPage', () => ({
  default: () => <div>messages-page</div>,
}));

// Stands in for any page that guards unsaved changes: proves useBlocker works
// inside the descendant <Routes> tree that App mounts under its data router.
vi.mock('@/pages/connectors/ConnectorProfileEditPage', async () => {
  const { useBlocker } = await import('react-router-dom');
  return {
    default: function GuardedPage() {
      const blocker = useBlocker(true);
      return <div>guarded-page:{blocker.state}</div>;
    },
  };
});

vi.mock('@/pages/process-model-detail/ProcessModelDetailPage', () => ({
  default: () => <div>process-model-detail-page</div>,
}));

/** Same route list as App (data router); `path` may be a history stack, the
 * last entry being the current page. */
function renderRoutes(path: string | string[]) {
  const entries = Array.isArray(path) ? path : [path];
  const router = createMemoryRouter(appRoutes, {
    initialEntries: entries,
    initialIndex: entries.length - 1,
  });
  render(<RouterProvider router={router} />);
  return router;
}

describe('AppRoutes tenant gate', () => {
  it('keeps routed content and unsaved input mounted while the app-root offline banner changes', () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);
    const onLine = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    try {
      render(<StrictMode><App /></StrictMode>);
      const draft = screen.getByLabelText('Home draft');
      fireEvent.change(draft, { target: { value: 'Unsaved draft' } });
      act(() => {
        onLine.mockReturnValue(false);
        window.dispatchEvent(new Event('offline'));
      });
      expect(screen.getByRole('alert')).toHaveTextContent("You're offline.");
      expect(screen.getByText('home-page')).toBeInTheDocument();
      expect(screen.getByLabelText('Home draft')).toBe(draft);
      act(() => {
        onLine.mockReturnValue(true);
        window.dispatchEvent(new Event('online'));
      });
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
      expect(screen.getByLabelText('Home draft')).toBe(draft);
      expect(draft).toHaveValue('Unsaved draft');
    } finally {
      onLine.mockRestore();
    }
  });
  afterEach(() => {
    vi.clearAllMocks();
  });

  it('shows the landing gate when logged out and does not auto-redirect to Keycloak', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(true);

    renderRoutes('/');

    expect(await screen.findByText('tenant-gate')).toBeInTheDocument();
    expect(screen.queryByText('home-page')).not.toBeInTheDocument();
    expect(screen.queryByText('Redirecting to sign in...')).not.toBeInTheDocument();
  });

  it('renders the app shell when the tenant cookie gate is not shown', () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(screen.getByText('home-page')).toBeInTheDocument();
    expect(screen.queryByText('tenant-gate')).not.toBeInTheDocument();
  });

  it('re-opens the gate on /tenant', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(true);

    renderRoutes('/tenant');

    expect(await screen.findByText('tenant-gate')).toBeInTheDocument();
    expect(screen.queryByText('home-page')).not.toBeInTheDocument();
  });

  it('does not intercept /accept-invitation', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(true);

    renderRoutes('/accept-invitation');

    expect(await screen.findByText('accept-invitation')).toBeInTheDocument();
    expect(screen.queryByText('tenant-gate')).not.toBeInTheDocument();
    expect(mockShouldShowTenantSelectionGate).not.toHaveBeenCalled();
  });

  it('renders the tenants registry when the gate is not shown', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/tenants');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('tenants-page')).toBeInTheDocument();
  });

  it('renders Tenant Management when the gate is not shown', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/tenant-management');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('tenant-management-page')).toBeInTheDocument();
  });

  it('renders Tenant Management for a specific tenant', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/tenant-management/t1');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('tenant-management-page')).toBeInTheDocument();
  });

  it('redirects /configuration to the configuration variables list', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/configuration');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('configuration-variables-page')).toBeInTheDocument();
  });

  it('renders Connectors when the gate is not shown', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/connectors');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('connectors-page')).toBeInTheDocument();
  });

  it('renders MCP Connection when the gate is not shown', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/mcp-connection');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('mcp-connection-page')).toBeInTheDocument();
  });

  it('renders Messages when the gate is not shown', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);

    renderRoutes('/messages');

    expect(screen.getByText('app-shell')).toBeInTheDocument();
    expect(await screen.findByText('messages-page')).toBeInTheDocument();
  });

  it('moves Back and Forward across route boundaries', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);
    const router = renderRoutes(['/messages', '/connectors']);

    expect(await screen.findByText('connectors-page')).toBeInTheDocument();
    await act(() => router.navigate(-1));
    expect(await screen.findByText('messages-page')).toBeInTheDocument();
    await act(() => router.navigate(1));
    expect(await screen.findByText('connectors-page')).toBeInTheDocument();
  });

  it('keeps query and hash on a deep link and on in-app navigation', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);
    const router = renderRoutes('/messages?status=open#latest');

    expect(await screen.findByText('messages-page')).toBeInTheDocument();
    expect(router.state.location).toMatchObject({ search: '?status=open', hash: '#latest' });
    await act(() => router.navigate('/connectors?q=http#top'));
    expect(await screen.findByText('connectors-page')).toBeInTheDocument();
    expect(router.state.location).toMatchObject({ search: '?q=http', hash: '#top' });
  });

  it('lets a nested page block browser Back with useBlocker', async () => {
    mockShouldShowTenantSelectionGate.mockReturnValue(false);
    const router = renderRoutes(['/connectors', '/connectors/http/profiles/new']);

    expect(await screen.findByText('guarded-page:unblocked')).toBeInTheDocument();
    await act(() => router.navigate(-1));
    expect(await screen.findByText('guarded-page:blocked')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/connectors/http/profiles/new');
  });
});
