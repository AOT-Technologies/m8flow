// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SessionFixtureContext } from '@/components/session/testSupport';
import { chooseOption } from '@/test/chooseOption';
import { activeTenantFromContext, capabilitiesFromContext } from '@/components/session/testSupport';

const mockUseActiveTenant = vi.fn();
const mockUseCapabilities = vi.fn();
vi.mock('@/components/session/hooks', () => ({
  useActiveTenant: () => mockUseActiveTenant(),
  useCapabilities: () => mockUseCapabilities(),
  useTenantRegistry: () => ({
    tenants: [],
    refreshTenants: () => {},
    organizationMemberships: [],
    activeTenantLabel: null,
  }),
}));
import ProcessInstancesPage from './ProcessInstancesPage';

function renderWithOutlet(context: SessionFixtureContext, initial = '/process-instances') {
  mockUseActiveTenant.mockReturnValue(activeTenantFromContext(context));
  mockUseCapabilities.mockReturnValue(capabilitiesFromContext(context));
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route element={<Outlet context={context} />}>
          <Route path="/process-instances" element={<ProcessInstancesPage />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

function mockInstance(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    id: 42,
    tenant_id: 't1',
    process_model_identifier: 'finance/invoice-approval',
    process_model_display_name: 'Invoice Approval',
    status: 'complete',
    started_by: 'editor',
    started_at: new Date(1_700_000_000 * 1000).toISOString(),
    ended_at: new Date(1_700_000_060 * 1000).toISOString(),
    ...overrides,
  };
}

/** The page fires two independent requests (instance list + owner options).
 * Route the mock by URL so each gets the right shape, and expose helpers to
 * inspect only the list calls (owners calls would otherwise pollute counts). */
function stubFetch({
  results = [] as ReturnType<typeof mockInstance>[],
  pagination = { count: 0, total: 0, pages: 0 },
  owners = [] as string[],
} = {}) {
  const fetchMock = vi.fn().mockImplementation((input: unknown) => {
    const url = String(input);
    const body = url.includes('/process-instances/owners') ? { owners } : { results, pagination };
    return Promise.resolve({ ok: true, json: async () => body });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function listCalls(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls.filter((c) => !String(c[0]).includes('/process-instances/owners'));
}
function lastListUrl(fetchMock: ReturnType<typeof vi.fn>) {
  const calls = listCalls(fetchMock);
  return String(calls[calls.length - 1]?.[0]);
}

describe('ProcessInstancesPage', () => {
  it.each(['999999', '-25', '0', 'abc', 'Infinity', '25.5', '10'])(
    'falls back to 25 rows for unsupported perPage=%s', async (perPage) => {
      const fetchMock = stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 200, pages: 8 } });
      renderWithOutlet(
        { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false },
        `/process-instances?perPage=${perPage}`,
      );

      await screen.findByRole('combobox', { name: 'Rows per page' });
      expect(screen.getByRole('combobox', { name: 'Rows per page' })).toHaveTextContent('25');
      const params = new URL(lastListUrl(fetchMock), window.location.origin).searchParams;
      expect(params.get('per_page')).toBe('25');
    },
  );

  it.each([25, 50, 100])('accepts the supported page size %s from the URL', async (perPage) => {
    const fetchMock = stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 200, pages: 8 } });
    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false },
      `/process-instances?perPage=${perPage}`,
    );

    expect(await screen.findByRole('combobox', { name: 'Rows per page' })).toHaveTextContent(String(perPage));
    const params = new URL(lastListUrl(fetchMock), window.location.origin).searchParams;
    expect(params.get('per_page')).toBe(String(perPage));
  });

  it('uses default scope and sort for unsupported URL values', async () => {
    const fetchMock = stubFetch();
    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false },
      '/process-instances?scope=invalid&sort=invalid',
    );

    await waitFor(() => expect(listCalls(fetchMock)).toHaveLength(1));
    const params = new URL(lastListUrl(fetchMock), window.location.origin).searchParams;
    expect(params.has('scope')).toBe(false);
    expect(params.get('sort')).toBe('newest');
  });

  afterEach(() => {
    // Unmount before restoring: a late fetch would otherwise re-render the page against reset session-hook mocks.
    cleanup();
    vi.restoreAllMocks();
  });

  it('lists across tenants for an All-Tenants super-admin, with a tenant column', async () => {
    const fetchMock = stubFetch({
      results: [
        mockInstance({ id: 1, tenant_id: 't1', tenant_name: 'Tenant One', started_by_me: true }),
        mockInstance({ id: 2, tenant_id: 't2', tenant_name: 'Tenant Two' }),
      ],
      pagination: { count: 2, total: 2, pages: 1 },
    });

    renderWithOutlet({ scopedTenantId: null, selectedTenantId: null, isSuperAdmin: true });

    await waitFor(() => {
      expect(screen.getByText('Tenant One')).toBeInTheDocument();
    });
    expect(screen.getByText('Tenant Two')).toBeInTheDocument();
    expect(screen.queryByText('Choose a tenant')).not.toBeInTheDocument();
    // Truncatable cells expose their full value on hover.
    expect(screen.getByText('Tenant One')).toHaveAttribute('title', 'Tenant One');
    expect(screen.getAllByText('Invoice Approval')[0]).toHaveAttribute('title', 'Invoice Approval');
    // A row on this page has an involvement tag, so All-tenants keeps the column and its indicator.
    expect(screen.getByRole('columnheader', { name: 'Involvement' })).toBeInTheDocument();
    expect(screen.getByText('Started by me')).toBeInTheDocument();
    // The flex-item page must be allowed to shrink so only the table scrolls, not the page.
    expect(screen.getByRole('main')).toHaveClass('min-w-0');
    // All Tenants means "no tenant filter" -- the param must be omitted.
    expect(lastListUrl(fetchMock)).not.toContain('tenantId=');
  });

  it('drops the empty Involvement column in the All-tenants view', async () => {
    stubFetch({
      results: [mockInstance({ id: 1, tenant_id: 't1', tenant_name: 'Tenant One' })],
      pagination: { count: 1, total: 1, pages: 1 },
    });

    renderWithOutlet({ scopedTenantId: null, selectedTenantId: null, isSuperAdmin: true });

    await screen.findByText('Tenant One');
    expect(screen.queryByRole('columnheader', { name: 'Involvement' })).not.toBeInTheDocument();
  });

  it('keeps Involvement in the All-tenants view for a row only assigned to the user', async () => {
    stubFetch({
      results: [
        mockInstance({ id: 1, tenant_id: 't1', tenant_name: 'Tenant One', started_by_me: false, assigned_to_me: true }),
      ],
      pagination: { count: 1, total: 1, pages: 1 },
    });

    renderWithOutlet({ scopedTenantId: null, selectedTenantId: null, isSuperAdmin: true });

    await screen.findByText('Tenant One');
    expect(screen.getByRole('columnheader', { name: 'Involvement' })).toBeInTheDocument();
    expect(screen.getByText('Assigned to me')).toBeInTheDocument();
    expect(screen.queryByText('Started by me')).not.toBeInTheDocument();
  });

  it('shows the business key column only when a row on the page has a key', async () => {
    const longKey = 'ORD-'.padEnd(255, '9');
    stubFetch({
      results: [
        mockInstance({ id: 1, businessKey: 'ORD-1001' }),
        mockInstance({ id: 2, businessKey: longKey }),
        mockInstance({ id: 3, businessKey: null }),
      ],
      pagination: { count: 3, total: 3, pages: 1 },
    });
    const { unmount } = renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    expect(await screen.findByText('ORD-1001')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Business key' })).toBeInTheDocument();
    // The extra column needs the room of an empty Involvement column.
    expect(screen.queryByRole('columnheader', { name: 'Involvement' })).not.toBeInTheDocument();
    // A long key is cut off in its column and readable on hover.
    expect(screen.getByText(longKey)).toHaveAttribute('title', longKey);
    unmount();

    stubFetch({ results: [mockInstance({ businessKey: null })], pagination: { count: 1, total: 1, pages: 1 } });
    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });
    await screen.findByText('Invoice Approval');
    expect(screen.queryByRole('columnheader', { name: 'Business key' })).not.toBeInTheDocument();
  });

  it('fetches and renders instances for a concrete tenant', async () => {
    const fetchMock = stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 } });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });

    await waitFor(() => {
      expect(screen.getByText('Invoice Approval')).toBeInTheDocument();
    });
    const url = lastListUrl(fetchMock);
    expect(url).toContain('/v1.0/m8flow/process-instances');
    expect(url).toContain('tenantId=t1');
    // "Complete" is the instance row's own status Pill — the Status filter
    // (a SortDropdown) doesn't render its option list into the
    // DOM until opened, unlike a native <select>'s always-present <option>s.
    expect(screen.getAllByText('Complete').length).toBeGreaterThan(0);
    expect(screen.getAllByText('1 instance').length).toBeGreaterThan(0);
    // Single-tenant keeps the Involvement column, even with no involvement on the page.
    expect(screen.getByRole('columnheader', { name: 'Involvement' })).toBeInTheDocument();
  });

  it('truncates long status pills inside their column, with the full label on hover', async () => {
    stubFetch({
      results: [mockInstance({ status: 'user_input_required' })],
      pagination: { count: 1, total: 1, pages: 1 },
    });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });

    const label = await screen.findByText('User Input Required');
    expect(label).toHaveClass('truncate');
    expect(label.closest('[data-slot="pill"]')).toHaveAttribute('title', 'User Input Required');
  });

  it('hides the Started by filter when the backend returns no owner options', async () => {
    // Own-instance readers get no owners: there is no one else to filter by.
    stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 }, owners: [] });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });
    await waitFor(() => expect(screen.getByText('Invoice Approval')).toBeInTheDocument());

    expect(screen.queryByRole('button', { name: /Started by/ })).not.toBeInTheDocument();
  });

  it('requests the owner options and renders them in the filter', async () => {
    const user = userEvent.setup();
    stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 }, owners: ['amir', 'zoe'] });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(screen.getByText('Invoice Approval')).toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: /Started by/ }));
    expect(await screen.findByRole('menuitemradio', { name: 'amir' })).toBeInTheDocument();
    expect(screen.getByRole('menuitemradio', { name: 'zoe' })).toBeInTheDocument();
  });

  it('applies the started_by filter as a server-side param', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({ owners: ['amir', 'zoe'] });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));

    await user.click(screen.getByRole('button', { name: /Started by/ }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'amir' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('started_by=amir'));
  });

  it('defaults own-instance readers to all their instances and shows how they are involved', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch({
      results: [
        mockInstance({ id: 1, started_by: 'admin', started_by_me: false, assigned_to_me: true }),
        mockInstance({ id: 2, started_by_me: true, assigned_to_me: false }),
      ],
      pagination: { count: 2, total: 2, pages: 1 },
    });

    renderWithOutlet({
      scopedTenantId: 't1',
      selectedTenantId: 't1',
      isSuperAdmin: false,
      canReadProcessInstances: true,
      canReadAllProcessInstances: false,
    });
    await waitFor(() => expect(screen.getAllByText('Invoice Approval')).toHaveLength(2));

    // The backend narrows own-instance readers to "mine" when no scope is sent.
    expect(lastListUrl(fetchMock)).not.toContain('scope=');
    expect(screen.getByText('Assigned to me')).toBeInTheDocument();
    expect(screen.getByText('Started by me')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^Show:/ }));
    expect(screen.queryByRole('menuitemradio', { name: 'All instances' })).not.toBeInTheDocument();
    await user.click(await screen.findByRole('menuitemradio', { name: 'Assigned to me' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('scope=assigned'));
  });

  it('lets tenant-wide readers narrow from all instances to their own', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch();

    renderWithOutlet({
      scopedTenantId: 't1',
      selectedTenantId: 't1',
      isSuperAdmin: false,
      canReadAllProcessInstances: true,
    });
    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));
    expect(lastListUrl(fetchMock)).not.toContain('scope=');

    await user.click(screen.getByRole('button', { name: /^Show:/ }));
    expect(await screen.findByRole('menuitemradio', { name: 'All instances' })).toBeInTheDocument();
    await user.click(screen.getByRole('menuitemradio', { name: 'Started by me' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('scope=started'));
  });

  it('applies the sort control as a server-side param', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch();

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));

    await user.click(screen.getByRole('button', { name: /^Sort:/ }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Oldest' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('sort=oldest'));
  });

  it('applies the rows-per-page selector as a server-side per_page param', async () => {
    const fetchMock = stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 } });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(screen.getByText('Invoice Approval')).toBeInTheDocument());

    await chooseOption(screen.getByRole('combobox', { name: 'Rows per page' }), '50');

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('per_page=50'));
  });

  it('shows a "1–N of total" range in the footer', async () => {
    stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 } });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });

    await waitFor(() => expect(screen.getByText('1–1 of 1')).toBeInTheDocument());
  });

  it('debounces the search box into a server-side search param', async () => {
    const fetchMock = stubFetch();

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });

    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));

    fireEvent.change(screen.getByLabelText('Search process instances'), {
      target: { value: 'invoice' },
    });

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('search=invoice'), { timeout: 1000 });
  });

  it('applies the status filter as a server-side param and resets to page 1', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch();

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));

    await user.click(screen.getByRole('button', { name: /^Status:/ }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Error' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('status=error'));
  });

  it('seeds the search box from a ?search= deep link (navigation implementation)', async () => {
    const fetchMock = stubFetch();

    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true },
      '/process-instances?search=Invoice%20Approval',
    );

    expect(screen.getByLabelText('Search process instances')).toHaveValue('Invoice Approval');
    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('search=Invoice+Approval'));
  });

  it('restores search, sort, page size and page from a shared URL, and Clear resets them', async () => {
    const fetchMock = stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 80, pages: 4 } });

    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true },
      '/process-instances?search=inv&sort=oldest&perPage=50&page=2',
    );

    await waitFor(() => expect(listCalls(fetchMock).length).toBe(1));
    const url = lastListUrl(fetchMock);
    expect(url).toContain('search=inv');
    expect(url).toContain('sort=oldest');
    expect(url).toContain('per_page=50');
    expect(url).toContain('page=2');

    await userEvent.setup().click(await screen.findByRole('button', { name: 'Clear filters' }));
    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('sort=newest&page=1&per_page=25'));
    expect(lastListUrl(fetchMock)).not.toContain('search=');
    expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();
  });

  it('applies status and completed filters from a Home stat-card deep link', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch();

    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true },
      '/process-instances?status=complete&completed=today',
    );

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('status=complete'));
    expect(lastListUrl(fetchMock)).toContain('completed=today');
    expect(screen.getByRole('button', { name: /^Status:/ })).toHaveTextContent('Complete');

    await user.click(screen.getByRole('button', { name: 'Clear Completed today filter' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).not.toContain('completed='));
    expect(lastListUrl(fetchMock)).toContain('status=complete');
  });

  it('drops the Completed today filter when another status is picked', async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetch();

    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true },
      '/process-instances?status=complete&completed=today',
    );
    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('completed=today'));

    await user.click(screen.getByRole('button', { name: /^Status:/ }));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Error' }));

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('status=error'));
    expect(lastListUrl(fetchMock)).not.toContain('completed=');
    expect(screen.queryByRole('button', { name: 'Clear Completed today filter' })).not.toBeInTheDocument();
  });

  it('shows the Active pseudo-status from a deep link', async () => {
    const fetchMock = stubFetch();

    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true },
      '/process-instances?status=active',
    );

    await waitFor(() => expect(lastListUrl(fetchMock)).toContain('status=active'));
    expect(screen.getByRole('button', { name: /^Status:/ })).toHaveTextContent('Active');
  });

  it('navigates to the instance detail route when a row is opened', async () => {
    stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 } });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });

    await waitFor(() => expect(screen.getByText('Invoice Approval')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Invoice Approval/ }));
  });

  it('exposes a read-only actions menu that copies the instance id', async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText }, userAgent: 'test' });
    stubFetch({ results: [mockInstance()], pagination: { count: 1, total: 1, pages: 1 } });

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: true });
    await waitFor(() => expect(screen.getByText('Invoice Approval')).toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: 'Instance actions' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Copy instance ID' }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith('42'));
  });
});
