// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/lib/api';
import type { SessionFixtureContext } from '@/components/session/testSupport';
import {
  activeTenantFromContext,
  capabilitiesFromContext,
  tenantRegistryFromContext,
} from '@/components/session/testSupport';
import TenantManagementPage from './TenantManagementPage';

const mockUseActiveTenant = vi.fn();
const mockUseCapabilities = vi.fn();
const mockUseTenantRegistry = vi.fn();
vi.mock('@/components/session/hooks', () => ({
  useActiveTenant: () => mockUseActiveTenant(),
  useCapabilities: () => mockUseCapabilities(),
  useTenantRegistry: () => mockUseTenantRegistry(),
}));

const mockFetchTenantMembers = vi.fn();
const mockFetchAvailableTenantUsers = vi.fn();
const mockAddTenantMember = vi.fn();
const mockRemoveTenantMember = vi.fn();
const mockFetchTenantGroups = vi.fn();
const mockAddTenantGroupMember = vi.fn();
const mockRemoveTenantGroupMember = vi.fn();
const mockCreateTenantGroup = vi.fn();
const mockRenameTenantGroup = vi.fn();
const mockDeleteTenantGroup = vi.fn();
const mockGrantTenantGroupRole = vi.fn();
const mockRevokeTenantGroupRole = vi.fn();
const mockFetchTenantInvitations = vi.fn();
const mockCreateTenantInvitation = vi.fn();
const mockResendTenantInvitation = vi.fn();
const mockRevokeTenantInvitation = vi.fn();
const mockUpdateTenantName = vi.fn();
const mockRefreshTenants = vi.fn();
const mockGetSelectedTenantId = vi.fn((): string | null => 't1');
const mockGetActiveTenantDisplayLabel = vi.fn((): string | null => 'Acme Corp');

vi.mock('@/lib/auth', () => ({
  getSelectedTenantId: () => mockGetSelectedTenantId(),
  getActiveTenantDisplayLabel: () => mockGetActiveTenantDisplayLabel(),
}));

vi.mock('@/lib/tenantAdminApi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/tenantAdminApi')>(
    '@/lib/tenantAdminApi',
  );
  return {
    ...actual,
    fetchTenantMembers: (...args: unknown[]) => mockFetchTenantMembers(...args),
    fetchAvailableTenantUsers: (...args: unknown[]) => mockFetchAvailableTenantUsers(...args),
    addTenantMember: (...args: unknown[]) => mockAddTenantMember(...args),
    removeTenantMember: (...args: unknown[]) => mockRemoveTenantMember(...args),
    fetchTenantGroups: (...args: unknown[]) => mockFetchTenantGroups(...args),
    addTenantGroupMember: (...args: unknown[]) => mockAddTenantGroupMember(...args),
    removeTenantGroupMember: (...args: unknown[]) => mockRemoveTenantGroupMember(...args),
    createTenantGroup: (...args: unknown[]) => mockCreateTenantGroup(...args),
    renameTenantGroup: (...args: unknown[]) => mockRenameTenantGroup(...args),
    deleteTenantGroup: (...args: unknown[]) => mockDeleteTenantGroup(...args),
    grantTenantGroupRole: (...args: unknown[]) => mockGrantTenantGroupRole(...args),
    revokeTenantGroupRole: (...args: unknown[]) => mockRevokeTenantGroupRole(...args),
  };
});

vi.mock('@/lib/tenantsApi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/tenantsApi')>('@/lib/tenantsApi');
  return {
    ...actual,
    updateTenantName: (...args: unknown[]) => mockUpdateTenantName(...args),
  };
});

vi.mock('@/lib/invitationManagementApi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/invitationManagementApi')>(
    '@/lib/invitationManagementApi',
  );
  return {
    ...actual,
    fetchTenantInvitations: (...args: unknown[]) => mockFetchTenantInvitations(...args),
    createTenantInvitation: (...args: unknown[]) => mockCreateTenantInvitation(...args),
    resendTenantInvitation: (...args: unknown[]) => mockResendTenantInvitation(...args),
    revokeTenantInvitation: (...args: unknown[]) => mockRevokeTenantInvitation(...args),
  };
});

function LocationProbe() {
  return <output data-testid="list-query">{useLocation().search}</output>;
}

function renderWithOutlet(
  context: Partial<SessionFixtureContext> = {},
  path = '/tenant-management',
) {
  const full: SessionFixtureContext = {
    scopedTenantId: null,
    selectedTenantId: null,
    isSuperAdmin: false,
    canManageTenant: true,
    refreshTenants: mockRefreshTenants,
    ...context,
  };
  mockUseActiveTenant.mockReturnValue({
    ...activeTenantFromContext(full),
    // TenantManagement reads the cookie-authoritative active tenant, which the
    // suite supplies via the getSelectedTenantId mock — not scopedTenantId.
    activeTenantId: mockGetSelectedTenantId(),
  });
  mockUseCapabilities.mockReturnValue(capabilitiesFromContext(full));
  mockUseTenantRegistry.mockReturnValue(tenantRegistryFromContext(full));
  return render(
    <MemoryRouter initialEntries={[path]}>
      <LocationProbe />
      <Routes>
        <Route element={<Outlet context={full} />}>
          <Route path="/tenants" element={<div data-testid="tenants-registry">tenants-list</div>} />
          <Route path="/tenant-management" element={<TenantManagementPage />} />
          <Route path="/tenant-management/:tenantId" element={<TenantManagementPage />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

const EDITOR = {
  id: 'u1',
  username: 'editor',
  email: 'editor@example.com',
  display_name: 'Ed Itor',
  roles: ['editor'] as const,
  groups: [{ id: 'g1', name: 'editors' }],
};

const GROUPS = {
  tenant_id: 't1',
  search: '',
  offset: 0,
  limit: 100,
  has_more: false,
  groups: [
    {
      id: 'g1',
      name: 'editors',
      path: '/editors',
      mapped_roles: ['editor'],
      member_count: 1,
      members: [],
    },
    {
      id: 'g2',
      name: 'reviewers',
      path: '/reviewers',
      mapped_roles: ['reviewer'],
      member_count: 0,
      members: [],
    },
    {
      id: 'g3',
      name: 'support',
      path: '/support',
      mapped_roles: ['support'],
      member_count: 0,
      members: [],
    },
  ],
};

describe('TenantManagementPage', () => {
  afterEach(() => {
    vi.clearAllMocks();
    mockGetSelectedTenantId.mockReturnValue('t1');
    mockGetActiveTenantDisplayLabel.mockReturnValue('Acme Corp');
    mockFetchTenantMembers.mockResolvedValue({
      tenant_id: 't1',
      search: '',
      offset: 0,
      limit: 10,
      has_more: false,
      members: [EDITOR],
    });
    mockFetchTenantGroups.mockResolvedValue(GROUPS);
    mockFetchTenantInvitations.mockResolvedValue({
      tenant_id: 't1',
      results: [],
      total: 0,
      offset: 0,
      limit: 100,
    });
    mockFetchAvailableTenantUsers.mockResolvedValue({
      tenant_id: 't1',
      search: '',
      offset: 0,
      limit: 10,
      has_more: false,
      users: [{ id: 'u2', username: 'reviewer', email: 'r@example.com', display_name: 'Rev' }],
    });
  });

  it('explains denial and does not fetch when the role cannot manage the tenant', () => {
    renderWithOutlet({ canManageTenant: false });
    expect(screen.getByText('Not available')).toBeInTheDocument();
    expect(mockFetchTenantMembers).not.toHaveBeenCalled();
    expect(screen.queryByTestId('tenant-member-add-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tenant-invite-user-button')).not.toBeInTheDocument();
  });

  it('redirects super-admin from /tenant-management to the tenants registry', () => {
    renderWithOutlet({
      isSuperAdmin: true,
      scopedTenantId: null,
      selectedTenantId: null,
      canManageTenant: true,
    });
    expect(screen.getByTestId('tenants-registry')).toBeInTheDocument();
    expect(mockFetchTenantMembers).not.toHaveBeenCalled();
  });

  it('lists members for a tenant-admin using the active-tenant cookie', async () => {
    renderWithOutlet({ canManageTenant: true, isSuperAdmin: false });

    expect(await screen.findByText('Ed Itor')).toBeInTheDocument();
    expect(screen.getAllByText('editor').length).toBeGreaterThan(0);
    expect(screen.getByTestId('tenant-member-role-chip-editor-editor')).toBeInTheDocument();
    expect(screen.getByTestId('tenant-member-group-chip-editor-editors')).toBeInTheDocument();
    expect(mockFetchTenantMembers).toHaveBeenCalledWith('t1', {
      search: '',
      offset: 0,
      limit: 10,
    });
    // Tenant ID is internal — never rendered in the header.
    expect(screen.queryByText('t1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tenant-invite-user-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('pending-invitations-panel')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Tenants' })).not.toBeInTheDocument();
    expect(mockFetchTenantInvitations).not.toHaveBeenCalled();

    // Groups lives on its own tab (Users is the default) — the Groups tab's
    // own count badge reads from the same fetch, so it's already right
    // without switching.
    expect(screen.getByRole('tab', { name: /Groups/ })).toHaveTextContent('3');
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    // The Groups panel is a fresh mount on tab switch (see TenantAdminPanel's
    // own comment on why Groups/Users unmount-on-switch is fine but
    // Invitations isn't) — its own fetch resolves async, so its table rows
    // need awaiting even though the toolbar's "Add Group" button (rendered
    // unconditionally, not gated on the fetch) doesn't.
    expect(screen.getByTestId('tenant-group-add-button')).toBeInTheDocument();
    expect(await screen.findByTestId('tenant-group-name-cell-g1')).toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-role-chip-g1-editor')).toBeInTheDocument();
  });

  it('lists members for a super-admin against the tenant in the URL', async () => {
    mockGetSelectedTenantId.mockReturnValue(null);
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't9', name: 'Tenant Nine' }],
      },
      '/tenant-management/t9',
    );

    expect(await screen.findByText('Ed Itor')).toBeInTheDocument();
    expect(mockFetchTenantMembers).toHaveBeenCalledWith('t9', expect.any(Object));
    expect(screen.getByTestId('tenant-invite-user-button')).toBeInTheDocument();
    expect(screen.getByTestId('pending-invitations-panel')).toBeInTheDocument();
    expect(mockFetchTenantInvitations).toHaveBeenCalledWith('t9', { limit: 100 });
    expect(screen.getByRole('link', { name: 'Tenants' })).toHaveAttribute('href', '/tenants');
    expect(screen.getAllByText('Tenant Nine').length).toBeGreaterThan(0);
  });

  it('keeps the single Invite User button reachable from the Groups tab', async () => {
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't9', name: 'Tenant Nine' }],
      },
      '/tenant-management/t9',
    );
    await screen.findByText('Ed Itor');

    // Invite User lives in the header row next to Edit Tenant,
    // not in a per-tab toolbar, so exactly one exists and it survives a tab
    // switch away from Users.
    expect(screen.getAllByTestId('tenant-invite-user-button')).toHaveLength(1);
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    expect(screen.getAllByTestId('tenant-invite-user-button')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('tenant-invite-user-button'));
    expect(await screen.findByTestId('invite-user-email-input')).toBeInTheDocument();
  });

  it('debounces the search box into a server-side search param', async () => {
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.change(screen.getByTestId('tenant-member-search-input'), {
      target: { value: 'ed' },
    });

    await waitFor(
      () => {
        expect(mockFetchTenantMembers).toHaveBeenCalledWith(
          't1',
          expect.objectContaining({ search: 'ed', offset: 0, limit: 10 }),
        );
      },
      { timeout: 1000 },
    );
  });

  it('resets the URL page and member offset when a search changes on page 3', async () => {
    renderWithOutlet({ canManageTenant: true }, '/tenant-management?page=3');
    await screen.findByText('Ed Itor');
    expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
      't1', expect.objectContaining({ offset: 20 }),
    );

    fireEvent.change(screen.getByTestId('tenant-member-search-input'), { target: { value: 'ed' } });

    await waitFor(() => expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
      't1', expect.objectContaining({ search: 'ed', offset: 0 }),
    ));
    expect(screen.getByTestId('list-query')).toHaveTextContent('?search=ed');
    expect(screen.getByTestId('list-query')).not.toHaveTextContent('page=');
  });

  it('preserves the users search and page when visiting the Groups tab and returning', async () => {
    renderWithOutlet({ canManageTenant: true }, '/tenant-management?tab=users&page=4&search=ed');
    await screen.findByText('Ed Itor');

    await userEvent.click(screen.getByRole('tab', { name: /^Groups/ }));
    expect(screen.getByTestId('list-query')).toHaveTextContent('?tab=groups&page=4&search=ed');
    await userEvent.click(screen.getByRole('tab', { name: /^Users/ }));

    expect(await screen.findByTestId('tenant-member-search-input')).toHaveValue('ed');
    expect(screen.getByTestId('list-query')).toHaveTextContent('?page=4&search=ed');
    expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
      't1', expect.objectContaining({ search: 'ed', offset: 30 }),
    );
  });

  it.each(['', '&search=ed', '&page=3'])(
    'keeps the Groups tab independent from the remembered Users state %s', async (state) => {
      renderWithOutlet({ canManageTenant: true }, `/tenant-management?tab=groups${state}`);
      expect(await screen.findByRole('tab', { name: /^Groups/ })).toHaveAttribute('aria-selected', 'true');
      expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();

      await userEvent.click(screen.getByRole('tab', { name: /^Users/ }));
      await screen.findByTestId('tenant-member-search-input');
      if (state) {
        await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
        await waitFor(() => expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
          't1', expect.objectContaining({ search: '', offset: 0 }),
        ));
      }
      expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();
      expect(screen.getByTestId('list-query')).toBeEmptyDOMElement();
    },
  );

  it('clears member search and page while preserving an explicit Users tab', async () => {
    renderWithOutlet({ canManageTenant: true }, '/tenant-management?tab=users&search=ed&page=3');
    await screen.findByText('Ed Itor');
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }));

    expect(screen.getByTestId('list-query')).toHaveTextContent('?tab=users');
    expect(screen.getByRole('tab', { name: /^Users/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();
    await waitFor(() => expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
      't1', expect.objectContaining({ search: '', offset: 0 }),
    ));
  });

  it('does not offer member Clear for unrelated query keys', async () => {
    renderWithOutlet({ canManageTenant: true }, '/tenant-management?unrelated=value');
    await screen.findByText('Ed Itor');
    expect(screen.queryByRole('button', { name: 'Clear filters' })).not.toBeInTheDocument();
  });

  it('pages members with offset', async () => {
    mockFetchTenantMembers
      .mockResolvedValueOnce({
        tenant_id: 't1',
        search: '',
        offset: 0,
        limit: 10,
        has_more: true,
        members: [EDITOR],
      })
      .mockResolvedValueOnce({
        tenant_id: 't1',
        search: '',
        offset: 10,
        limit: 10,
        has_more: false,
        members: [{ ...EDITOR, username: 'viewer', display_name: 'Vi Ewer' }],
      });

    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    // Two "Next page" buttons exist on this page (members' pager and the
    // nested TenantGroupsSection's own pager) — the members one renders
    // first in DOM order.
    fireEvent.click(screen.getAllByRole('button', { name: 'Next page' })[0]);
    expect(await screen.findByText('viewer')).toBeInTheDocument();
    expect(mockFetchTenantMembers).toHaveBeenLastCalledWith(
      't1',
      expect.objectContaining({ offset: 10, limit: 10 }),
    );
  });

  it('adds an existing user with optional groups', async () => {
    mockAddTenantMember.mockResolvedValue({
      tenant_id: 't1',
      group_names: ['editors'],
      member: EDITOR,
    });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-add-button'));
    fireEvent.click(await screen.findByText('Rev'));
    fireEvent.click(screen.getByTestId('tenant-member-add-next'));
    fireEvent.click(await screen.findByTestId('tenant-add-member-group-editors'));
    fireEvent.click(screen.getByTestId('tenant-member-add-submit'));

    await waitFor(() => {
      expect(mockAddTenantMember).toHaveBeenCalledWith('t1', {
        username: 'reviewer',
        group_names: ['editors'],
      });
    });
  });

  it('keeps Next disabled on step 1 of the Add Member wizard until a user is picked', async () => {
    // Regression coverage for the map's own "Not yet specified" gap this
    // wizard closed: WizardModal's Continue button must stay disabled (not
    // silently advance, and never reach the add-member API) until step 1's
    // own selection state says otherwise.
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-add-button'));
    expect(await screen.findByTestId('tenant-member-add-next')).toBeDisabled();

    fireEvent.click(await screen.findByText('Rev'));
    expect(screen.getByTestId('tenant-member-add-next')).toBeEnabled();
    expect(mockAddTenantMember).not.toHaveBeenCalled();
  });

  it('removes a member after confirm', async () => {
    mockRemoveTenantMember.mockResolvedValue(undefined);
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-remove-button-editor'));
    expect(await screen.findByRole('heading', { name: 'Remove member' })).toBeInTheDocument();
    const removeButtons = screen.getAllByRole('button', { name: 'Remove' });
    fireEvent.click(removeButtons[removeButtons.length - 1]);

    await waitFor(() => {
      expect(mockRemoveTenantMember).toHaveBeenCalledWith('t1', 'editor');
    });
  });

  it('centers member row actions in one flex row with a destructive Remove', async () => {
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    const groupsButton = screen.getByTestId('tenant-member-manage-groups-button-editor');
    const removeButton = screen.getByTestId('tenant-member-remove-button-editor');
    // Baseline alignment in a plain text cell pushed the icon-first Groups
    // button ~3px above Remove; a shared items-center flex row fixes it.
    expect(removeButton.parentElement).toBe(groupsButton.parentElement);
    expect(removeButton.parentElement).toHaveClass('flex', 'items-center');
    expect(removeButton).toHaveAttribute('data-variant', 'ghost-destructive');
    expect(removeButton.querySelector('svg')).not.toBeNull();
  });

  it('assigns and removes a member’s groups', async () => {
    mockAddTenantGroupMember.mockResolvedValue({});
    mockRemoveTenantGroupMember.mockResolvedValue({});
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-manage-groups-button-editor'));
    fireEvent.click(await screen.findByTestId('tenant-member-group-toggle-reviewers'));
    fireEvent.click(screen.getByTestId('tenant-member-group-toggle-editors'));
    fireEvent.click(screen.getByTestId('tenant-member-groups-save'));

    await waitFor(() => {
      expect(mockAddTenantGroupMember).toHaveBeenCalledWith('t1', 'reviewers', 'editor');
      expect(mockRemoveTenantGroupMember).toHaveBeenCalledWith('t1', 'editors', 'editor');
    });
  });

  it('saves multiple new group memberships sequentially', async () => {
    let resolveFirstAdd: (() => void) | undefined;
    mockAddTenantGroupMember
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolveFirstAdd = resolve;
          }),
      )
      .mockResolvedValue({});

    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-manage-groups-button-editor'));
    fireEvent.click(await screen.findByTestId('tenant-member-group-toggle-reviewers'));
    fireEvent.click(screen.getByTestId('tenant-member-group-toggle-support'));
    fireEvent.click(screen.getByTestId('tenant-member-groups-save'));

    await waitFor(() => {
      expect(mockAddTenantGroupMember).toHaveBeenCalledWith('t1', 'reviewers', 'editor');
    });
    expect(mockAddTenantGroupMember).toHaveBeenCalledTimes(1);

    resolveFirstAdd?.();
    await waitFor(() => {
      expect(mockAddTenantGroupMember).toHaveBeenNthCalledWith(
        2,
        't1',
        'support',
        'editor',
      );
    });
  });

  it('explains when a group save partially succeeds', async () => {
    mockAddTenantGroupMember
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error('The second group could not be updated'));

    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-member-manage-groups-button-editor'));
    fireEvent.click(await screen.findByTestId('tenant-member-group-toggle-reviewers'));
    fireEvent.click(screen.getByTestId('tenant-member-group-toggle-support'));
    fireEvent.click(screen.getByTestId('tenant-member-groups-save'));

    expect(
      await screen.findByText(
        /Some group changes were applied before the save failed \(1 change was applied\)/,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('tenant-member-groups-save')).not.toBeInTheDocument();
    expect(mockAddTenantGroupMember).toHaveBeenCalledTimes(2);
  });

  it('creates a group after normalizing the name', async () => {
    mockCreateTenantGroup.mockResolvedValue({
      tenant_id: 't1',
      group: {
        id: 'g3',
        name: 'QA Reviewers',
        mapped_roles: [],
        member_count: 0,
        members: [],
      },
    });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(screen.getByTestId('tenant-group-add-button'));
    fireEvent.change(screen.getByTestId('tenant-group-name-input'), {
      target: { value: '  QA   Reviewers  ' },
    });
    fireEvent.click(screen.getByTestId('tenant-group-submit-button'));

    await waitFor(() => {
      expect(mockCreateTenantGroup).toHaveBeenCalledWith('t1', 'QA Reviewers', []);
    });
  });

  it('grants the roles picked during group creation', async () => {
    mockCreateTenantGroup.mockResolvedValue({
      tenant_id: 't1',
      group: { id: 'g3', name: 'QA Reviewers', mapped_roles: [], member_count: 0, members: [] },
    });
    mockGrantTenantGroupRole.mockResolvedValue({
      tenant_id: 't1',
      group: { id: 'g3', name: 'QA Reviewers', mapped_roles: ['reviewer'], member_count: 0, members: [] },
    });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(screen.getByTestId('tenant-group-add-button'));
    fireEvent.change(screen.getByTestId('tenant-group-name-input'), {
      target: { value: 'QA Reviewers' },
    });
    fireEvent.click(screen.getByTestId('tenant-group-create-role-checkbox-reviewer'));
    fireEvent.click(screen.getByTestId('tenant-group-create-role-checkbox-viewer'));
    fireEvent.click(screen.getByTestId('tenant-group-submit-button'));

    // Roles ride along with the create — no follow-up grant round trip.
    await waitFor(() => {
      expect(mockCreateTenantGroup).toHaveBeenCalledWith('t1', 'QA Reviewers', ['reviewer', 'viewer']);
    });
    expect(mockGrantTenantGroupRole).not.toHaveBeenCalled();
  });

  it('keeps a created group whose roles the directory did not apply', async () => {
    // 502 group_roles_not_applied: the group exists, the roles did not stick.
    mockCreateTenantGroup.mockRejectedValue(
      new ApiError('/groups', 502, 'POST', "Group 'QA Reviewers' was created, but these roles were not applied: reviewer."),
    );
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(screen.getByTestId('tenant-group-add-button'));
    fireEvent.change(screen.getByTestId('tenant-group-name-input'), {
      target: { value: 'QA Reviewers' },
    });
    fireEvent.click(screen.getByTestId('tenant-group-create-role-checkbox-reviewer'));
    fireEvent.click(screen.getByTestId('tenant-group-submit-button'));

    // Reported against the list, not as a failed create, and retryable.
    expect(
      await screen.findByText(/were not applied: reviewer\. Use Roles on the group row to retry\./),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('tenant-group-name-input')).not.toBeInTheDocument();
  });

  it('reports a plain create failure inside the dialog', async () => {
    mockCreateTenantGroup.mockRejectedValue(new ApiError('/groups', 409, 'POST', 'Group already exists.'));
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(screen.getByTestId('tenant-group-add-button'));
    fireEvent.change(screen.getByTestId('tenant-group-name-input'), {
      target: { value: 'QA Reviewers' },
    });
    fireEvent.click(screen.getByTestId('tenant-group-submit-button'));

    expect(await screen.findByText('Group already exists.')).toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-name-input')).toBeInTheDocument();
  });

  it('renames a group', async () => {
    mockRenameTenantGroup.mockResolvedValue({
      tenant_id: 't1',
      previous_group_name: 'reviewers',
      group: { ...GROUPS.groups[1], name: 'QA Reviewers' },
    });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(await screen.findByTestId('tenant-group-rename-button-reviewers'));
    fireEvent.change(screen.getByTestId('tenant-group-rename-input'), {
      target: { value: 'QA Reviewers' },
    });
    fireEvent.click(screen.getByTestId('tenant-group-rename-submit-button'));

    await waitFor(() => {
      expect(mockRenameTenantGroup).toHaveBeenCalledWith('t1', 'reviewers', 'QA Reviewers');
    });
  });

  it('deletes a group and keeps members in the tenant', async () => {
    mockDeleteTenantGroup.mockResolvedValue(undefined);
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    const groupDeleteButton = await screen.findByTestId('tenant-group-remove-button-reviewers');
    expect(groupDeleteButton).toHaveAttribute('data-variant', 'ghost-destructive');
    expect(groupDeleteButton.parentElement).toHaveClass('flex', 'items-center');
    fireEvent.click(groupDeleteButton);
    const deleteButtons = screen.getAllByRole('button', { name: 'Delete' });
    fireEvent.click(deleteButtons[deleteButtons.length - 1]);

    await waitFor(() => {
      expect(mockDeleteTenantGroup).toHaveBeenCalledWith('t1', 'reviewers');
    });
    expect(mockRemoveTenantMember).not.toHaveBeenCalled();
  });

  it('stages group role changes until Save', async () => {
    mockGrantTenantGroupRole.mockResolvedValue({
      tenant_id: 't1',
      group_name: 'reviewers',
      role_name: 'submitter',
      group: { ...GROUPS.groups[1], mapped_roles: ['reviewer', 'submitter'] },
    });
    mockRevokeTenantGroupRole.mockResolvedValue({
      tenant_id: 't1',
      group_name: 'reviewers',
      role_name: 'reviewer',
      group: { ...GROUPS.groups[1], mapped_roles: ['submitter'] },
    });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(await screen.findByTestId('tenant-group-manage-roles-button-reviewers'));
    expect(await screen.findByRole('heading', { name: 'Group roles' })).toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-roles-save')).toBeDisabled();
    expect(screen.queryByTestId('tenant-group-roles-unsaved')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('tenant-group-role-checkbox-reviewers-submitter'));
    fireEvent.click(screen.getByTestId('tenant-group-role-checkbox-reviewers-reviewer'));

    // Toggles are local until Save.
    expect(screen.getByTestId('tenant-group-role-checkbox-reviewers-submitter')).toBeChecked();
    expect(screen.getByTestId('tenant-group-role-checkbox-reviewers-reviewer')).not.toBeChecked();
    expect(screen.getByTestId('tenant-group-roles-unsaved')).toBeInTheDocument();
    expect(mockGrantTenantGroupRole).not.toHaveBeenCalled();
    expect(mockRevokeTenantGroupRole).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('tenant-group-roles-save'));

    await waitFor(() => {
      expect(mockGrantTenantGroupRole).toHaveBeenCalledWith('t1', 'reviewers', 'submitter');
      expect(mockRevokeTenantGroupRole).toHaveBeenCalledWith('t1', 'reviewers', 'reviewer');
    });
    expect(mockGrantTenantGroupRole.mock.invocationCallOrder[0]).toBeLessThan(
      mockRevokeTenantGroupRole.mock.invocationCallOrder[0],
    );
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    });
  });

  it('discards staged group role changes on Cancel', async () => {
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(await screen.findByTestId('tenant-group-manage-roles-button-reviewers'));
    const submitter = await screen.findByTestId('tenant-group-role-checkbox-reviewers-submitter');

    // Toggling back to the saved state is not an unsaved change.
    fireEvent.click(submitter);
    fireEvent.click(submitter);
    expect(screen.queryByTestId('tenant-group-roles-unsaved')).not.toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-roles-save')).toBeDisabled();

    fireEvent.click(submitter);
    fireEvent.click(screen.getByTestId('tenant-group-roles-cancel'));
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    });
    expect(mockGrantTenantGroupRole).not.toHaveBeenCalled();
    expect(mockRevokeTenantGroupRole).not.toHaveBeenCalled();

    // Reopening shows the saved roles, not the discarded picks.
    fireEvent.click(screen.getByTestId('tenant-group-manage-roles-button-reviewers'));
    expect(
      await screen.findByTestId('tenant-group-role-checkbox-reviewers-submitter'),
    ).not.toBeChecked();
    expect(screen.getByTestId('tenant-group-role-checkbox-reviewers-reviewer')).toBeChecked();

    // Closing with the X also discards without saving.
    fireEvent.click(screen.getByTestId('tenant-group-role-checkbox-reviewers-submitter'));
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    });
    expect(mockGrantTenantGroupRole).not.toHaveBeenCalled();
    expect(mockRevokeTenantGroupRole).not.toHaveBeenCalled();
  });

  it('keeps the roles dialog open and retries only what did not save', async () => {
    mockGrantTenantGroupRole.mockResolvedValue({
      tenant_id: 't1',
      group_name: 'reviewers',
      role_name: 'submitter',
      group: { ...GROUPS.groups[1], mapped_roles: ['reviewer', 'submitter'] },
    });
    mockRevokeTenantGroupRole
      .mockRejectedValueOnce(new Error('Directory unavailable'))
      .mockResolvedValueOnce({
        tenant_id: 't1',
        group_name: 'reviewers',
        role_name: 'reviewer',
        group: { ...GROUPS.groups[1], mapped_roles: ['submitter'] },
      });
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(await screen.findByTestId('tenant-group-manage-roles-button-reviewers'));
    fireEvent.click(await screen.findByTestId('tenant-group-role-checkbox-reviewers-submitter'));
    fireEvent.click(screen.getByTestId('tenant-group-role-checkbox-reviewers-reviewer'));
    fireEvent.click(screen.getByTestId('tenant-group-roles-save'));

    expect(
      await screen.findByText(/1 of 2 role changes were saved before the error\. Directory unavailable/),
    ).toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-roles-unsaved')).toBeInTheDocument();
    expect(screen.getByTestId('tenant-group-role-checkbox-reviewers-reviewer')).not.toBeChecked();

    fireEvent.click(screen.getByTestId('tenant-group-roles-save'));

    await waitFor(() => {
      expect(mockRevokeTenantGroupRole).toHaveBeenCalledTimes(2);
    });
    // The grant already landed; the retry must not resend it.
    expect(mockGrantTenantGroupRole).toHaveBeenCalledTimes(1);
    expect(mockRevokeTenantGroupRole).toHaveBeenLastCalledWith('t1', 'reviewers', 'reviewer');
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    });
  });

  it('closes a roles dialog mid-save and drops the late result', async () => {
    let rejectGrant: ((reason: unknown) => void) | undefined;
    mockGrantTenantGroupRole.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          rejectGrant = reject;
        }),
    );
    renderWithOutlet({ canManageTenant: true });
    await screen.findByText('Ed Itor');

    fireEvent.mouseDown(screen.getByRole('tab', { name: /Groups/ }));
    fireEvent.click(await screen.findByTestId('tenant-group-manage-roles-button-reviewers'));
    fireEvent.click(await screen.findByTestId('tenant-group-role-checkbox-reviewers-submitter'));
    fireEvent.click(screen.getByTestId('tenant-group-roles-save'));

    await waitFor(() => {
      expect(screen.getByTestId('tenant-group-role-checkbox-reviewers-submitter')).toBeDisabled();
    });
    // A hung request must not trap the user in the modal.
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    });

    await act(async () => {
      rejectGrant?.(new Error('Directory unavailable'));
    });
    // The late failure belongs to a closed dialog; it must not reopen it.
    expect(screen.queryByRole('heading', { name: 'Group roles' })).not.toBeInTheDocument();
    expect(screen.queryByText(/Directory unavailable/)).not.toBeInTheDocument();
  });

  it('renames the tenant display name', async () => {
    mockUpdateTenantName.mockResolvedValue(undefined);
    renderWithOutlet({ canManageTenant: true, isSuperAdmin: false });
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-management-edit-button'));
    fireEvent.change(screen.getByTestId('tenant-name'), { target: { value: 'Acme West' } });
    fireEvent.click(screen.getByTestId('tenant-save'));

    await waitFor(() => {
      expect(mockUpdateTenantName).toHaveBeenCalledWith('t1', 'Acme West');
    });
  });

  it('lets a super-admin create an invitation and surfaces a local accept link', async () => {
    const copyLink = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: copyLink },
    });
    mockCreateTenantInvitation.mockResolvedValue({
      tenant_id: 't1',
      invitation: {
        id: 'inv1',
        tenant_id: 't1',
        email: 'new@example.com',
        roles: ['editor'],
        status: 'PENDING',
        expires_at_in_seconds: 1_900_000_000,
        created_by: 'admin',
        created_at: new Date(1_800_000_000 * 1000).toISOString(),
        invitation_link: 'http://localhost:6853/accept-invitation?token=abc',
      },
    });
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't1', name: 'Acme Corp' }],
      },
      '/tenant-management/t1',
    );
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-invite-user-button'));
    fireEvent.change(screen.getByTestId('invite-user-email-input'), {
      target: { value: 'new@example.com' },
    });
    fireEvent.click(screen.getByTestId('invite-user-role-editor'));
    fireEvent.click(screen.getByTestId('invite-user-submit'));

    await waitFor(() => {
      expect(mockCreateTenantInvitation).toHaveBeenCalledWith('t1', {
        email: 'new@example.com',
        roles: ['editor'],
        validity_days: 7,
      });
    });
    expect(
      await screen.findByDisplayValue('http://localhost:6853/accept-invitation?token=abc'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('invite-copy-link'));
    await waitFor(() => {
      expect(copyLink).toHaveBeenCalledWith(
        'http://localhost:6853/accept-invitation?token=abc',
      );
    });
    expect(await screen.findByText('Copied')).toBeInTheDocument();
    expect(screen.queryByTestId('invite-user-submit')).not.toBeInTheDocument();
  });

  it('shows a helpful error when copying is unavailable', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: undefined,
    });
    mockCreateTenantInvitation.mockResolvedValue({
      tenant_id: 't1',
      invitation: {
        id: 'inv1',
        tenant_id: 't1',
        email: 'new@example.com',
        roles: ['editor'],
        status: 'PENDING',
        expires_at_in_seconds: 1_900_000_000,
        created_by: 'admin',
        created_at: new Date(1_800_000_000 * 1000).toISOString(),
        invitation_link: 'http://localhost:6853/accept-invitation?token=abc',
      },
    });
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't1', name: 'Acme Corp' }],
      },
      '/tenant-management/t1',
    );
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-invite-user-button'));
    fireEvent.change(screen.getByTestId('invite-user-email-input'), {
      target: { value: 'new@example.com' },
    });
    fireEvent.click(screen.getByTestId('invite-user-role-editor'));
    fireEvent.click(screen.getByTestId('invite-user-submit'));

    expect(
      await screen.findByDisplayValue('http://localhost:6853/accept-invitation?token=abc'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('invite-copy-link'));

    expect(
      await screen.findByText(
        'Copying is not available in this browser. Select the invitation URL to copy it.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText('Copied')).not.toBeInTheDocument();
  });

  it('shows a helpful error when copying the invitation URL fails', async () => {
    const copyLink = vi.fn().mockRejectedValue(new Error('Clipboard permission denied'));
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: copyLink },
    });
    mockCreateTenantInvitation.mockResolvedValue({
      tenant_id: 't1',
      invitation: {
        id: 'inv1',
        tenant_id: 't1',
        email: 'new@example.com',
        roles: ['editor'],
        status: 'PENDING',
        expires_at_in_seconds: 1_900_000_000,
        created_by: 'admin',
        created_at: new Date(1_800_000_000 * 1000).toISOString(),
        invitation_link: 'http://localhost:6853/accept-invitation?token=abc',
      },
    });
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't1', name: 'Acme Corp' }],
      },
      '/tenant-management/t1',
    );
    await screen.findByText('Ed Itor');

    fireEvent.click(screen.getByTestId('tenant-invite-user-button'));
    fireEvent.change(screen.getByTestId('invite-user-email-input'), {
      target: { value: 'new@example.com' },
    });
    fireEvent.click(screen.getByTestId('invite-user-role-editor'));
    fireEvent.click(screen.getByTestId('invite-user-submit'));

    expect(
      await screen.findByDisplayValue('http://localhost:6853/accept-invitation?token=abc'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('invite-copy-link'));

    expect(await screen.findByText('Clipboard permission denied')).toBeInTheDocument();
    expect(screen.queryByText('Copied')).not.toBeInTheDocument();
  });

  it('lists invitations and lets a super-admin resend or revoke', async () => {
    mockFetchTenantInvitations.mockResolvedValue({
      tenant_id: 't1',
      results: [
        {
          id: 'inv1',
          tenant_id: 't1',
          email: 'pending@example.com',
          roles: ['editor'],
          status: 'PENDING',
          expires_at_in_seconds: 1_900_000_000,
          created_by: 'admin',
          created_at: new Date(1_800_000_000 * 1000).toISOString(),
        },
        {
          id: 'inv2',
          tenant_id: 't1',
          email: 'done@example.com',
          roles: ['viewer'],
          status: 'ACCEPTED',
          expires_at_in_seconds: 1_900_000_000,
          created_by: 'admin',
          created_at: new Date(1_800_000_000 * 1000).toISOString(),
        },
      ],
      total: 2,
      offset: 0,
      limit: 100,
    });
    mockResendTenantInvitation.mockResolvedValue({
      tenant_id: 't1',
      invitation: { id: 'inv1', status: 'PENDING' },
    });
    mockRevokeTenantInvitation.mockResolvedValue({
      tenant_id: 't1',
      invitation: { id: 'inv1', status: 'REVOKED' },
    });
    renderWithOutlet(
      {
        canManageTenant: true,
        isSuperAdmin: true,
        scopedTenantId: null,
        selectedTenantId: null,
        tenants: [{ id: 't1', name: 'Acme Corp' }],
      },
      '/tenant-management/t1',
    );

    expect(await screen.findByText('pending@example.com')).toBeInTheDocument();
    expect(screen.getByText('done@example.com')).toBeInTheDocument();
    expect(screen.getByText('PENDING')).toBeInTheDocument();
    expect(screen.getByText('ACCEPTED')).toBeInTheDocument();
    expect(screen.getByTestId('invitation-resend-inv2')).toBeDisabled();
    expect(screen.getByTestId('invitation-revoke-inv2')).toBeDisabled();
    expect(screen.getByTestId('invitation-revoke-inv1')).toHaveAttribute(
      'data-variant',
      'ghost-destructive',
    );
    expect(screen.getByTestId('invitation-revoke-inv1').parentElement).toHaveClass(
      'flex',
      'items-center',
    );

    fireEvent.click(screen.getByTestId('invitation-resend-inv1'));
    await waitFor(() => {
      expect(mockResendTenantInvitation).toHaveBeenCalledWith('t1', 'inv1');
    });
    fireEvent.click(screen.getByTestId('invitation-revoke-inv1'));
    await waitFor(() => {
      expect(mockRevokeTenantInvitation).toHaveBeenCalledWith('t1', 'inv1');
    });
  });
});
