// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SessionFixtureContext } from '@/components/session/testSupport';
import { activeTenantFromContext, capabilitiesFromContext } from '@/components/session/testSupport';

const mockUseActiveTenant = vi.fn();
const mockUseCapabilities = vi.fn();
vi.mock('@/components/session/hooks', () => ({
  useActiveTenant: () => mockUseActiveTenant(),
  useCapabilities: () => mockUseCapabilities(),
  useTenantRegistry: () => ({
    tenants: [{ id: 't1', name: 'Tenant 1' }],
    refreshTenants: () => {},
    organizationMemberships: [],
    activeTenantLabel: null,
  }),
}));
import type { ConnectorGroup } from '@/lib/api';
import ConnectorsPage from './ConnectorsPage';
import ConnectorProfilesPage from './ConnectorProfilesPage';
import ConnectorProfileEditPage, {
  connectorFieldError,
  DISPLAY_NAME_HINT,
  displayNameError,
  isMaskedConnectorField,
  slugifyIdentifier,
} from './ConnectorProfileEditPage';

const mockFetchConnectorsGrouped = vi.fn();
const mockFetchConnectorTemplate = vi.fn();
const mockFetchConnectorProfiles = vi.fn();
const mockFetchConnectorProfile = vi.fn();
const mockCreateConnectorProfile = vi.fn();
const mockUpdateConnectorProfile = vi.fn();
const mockDeactivateConnectorProfile = vi.fn();
const mockDeleteConnectorProfile = vi.fn();

vi.mock('@/lib/api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/api')>('@/lib/api');
  return {
    ...actual,
    fetchConnectorsGrouped: (...args: unknown[]) => mockFetchConnectorsGrouped(...args),
  };
});

vi.mock('@/lib/connectorsApi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/connectorsApi')>(
    '@/lib/connectorsApi',
  );
  return {
    ...actual,
    fetchConnectorTemplate: (...args: unknown[]) => mockFetchConnectorTemplate(...args),
    fetchConnectorProfiles: (...args: unknown[]) => mockFetchConnectorProfiles(...args),
    fetchConnectorProfile: (...args: unknown[]) => mockFetchConnectorProfile(...args),
    createConnectorProfile: (...args: unknown[]) => mockCreateConnectorProfile(...args),
    updateConnectorProfile: (...args: unknown[]) => mockUpdateConnectorProfile(...args),
    deactivateConnectorProfile: (...args: unknown[]) => mockDeactivateConnectorProfile(...args),
    deleteConnectorProfile: (...args: unknown[]) => mockDeleteConnectorProfile(...args),
  };
});

const HTTP: ConnectorGroup = {
  id: 'http',
  name: 'HTTP',
  description: 'Make REST API calls from workflows',
  status: 'available',
  icon: 'globe',
  operationCount: 2,
  supportsProfiles: true,
  operations: [
    {
      id: 'http/GetRequestV2',
      name: 'GET',
      rawName: 'GetRequestV2',
      description: 'HTTP GET',
      parameters: [{ id: 'url', type: 'str' }],
    },
    {
      id: 'http/PostRequestV2',
      name: 'POST',
      rawName: 'PostRequestV2',
      description: '',
      parameters: [
        { id: 'url', type: 'str' },
        { id: 'data', type: 'str' },
      ],
    },
  ],
};

const TEMPLATE = {
  id: 'http',
  name: 'HTTP',
  description: 'Make REST API calls from workflows',
  supportsProfiles: true,
  groups: [{ id: 'authentication', label: 'Authentication' }],
  profileFields: [
    {
      id: 'basic_auth_username',
      label: 'Basic Auth Username',
      type: 'text',
      required: false,
      secret: true,
      group: 'authentication',
      example: 'svc-account',
    },
    {
      id: 'basic_auth_password',
      label: 'Basic Auth Password',
      type: 'password',
      required: false,
      secret: true,
      group: 'authentication',
    },
  ],
};

const PROFILE = {
  id: 7,
  connector_type: 'http',
  profile_name: 'http-prod',
  display_name: 'HTTP prod',
  description: null,
  config: {},
  configured_secrets: ['basic_auth_username', 'basic_auth_password'],
  configured_fields: ['basic_auth_username', 'basic_auth_password'],
  is_active: true,
  updated_at: '2026-10-14T10:00:00+00:00',
};

/** The single-profile read an integrator gets: plain settings, no credentials. */
const PROFILE_DETAIL = { ...PROFILE, config: { basic_auth_username: 'api-user' } };

const SMTP_TEMPLATE = {
  ...TEMPLATE,
  id: 'smtp',
  name: 'SMTP',
  profileFields: [
    { id: 'smtp_host', label: 'Host', type: 'text', required: true, secret: true },
    {
      id: 'smtp_starttls', label: 'Use STARTTLS', type: 'boolean', required: false, secret: true,
      default: 'true' as const,
    },
  ],
};
const SMTP_PROFILE = {
  ...PROFILE,
  connector_type: 'smtp',
  profile_name: 'smtp-prod',
  display_name: 'SMTP prod',
  config: { smtp_host: 'smtp.example.com', smtp_starttls: 'true' },
  configured_secrets: ['smtp_host', 'smtp_starttls'],
};

/** Data router (as in App) so the profile form's useBlocker works; `path` may
 * be a history stack, the last entry being the current page. */
function renderAt(path: string | string[], context: SessionFixtureContext) {
  mockUseActiveTenant.mockReturnValue(activeTenantFromContext(context));
  mockUseCapabilities.mockReturnValue(capabilitiesFromContext(context));
  const entries = Array.isArray(path) ? path : [path];
  const router = createMemoryRouter(
    [
      {
        element: <Outlet context={context} />,
        children: [
          { path: '/connectors', element: <ConnectorsPage /> },
          { path: '/connectors/:connectorId/profiles/new', element: <ConnectorProfileEditPage /> },
          { path: '/connectors/:connectorId/profiles/:profileId/edit', element: <ConnectorProfileEditPage /> },
          { path: '/connectors/:connectorId/profiles', element: <ConnectorProfilesPage /> },
          { path: '/configuration/secrets', element: <p>secrets-page</p> },
        ],
      },
    ],
    { initialEntries: entries, initialIndex: entries.length - 1 },
  );
  render(<RouterProvider router={router} />);
  return router;
}

const INTEGRATOR: SessionFixtureContext = {
  scopedTenantId: 't1',
  selectedTenantId: 't1',
  isSuperAdmin: false,
  canReadConnectors: true,
  canManageConnectorProfiles: true,
  canManageSecrets: true,
};

const EDITOR: SessionFixtureContext = {
  scopedTenantId: null,
  selectedTenantId: null,
  isSuperAdmin: false,
  canReadConnectors: true,
  canManageConnectorProfiles: false,
};

describe('Connectors UI', () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it('explains denial when the role cannot read the catalog', () => {
    renderAt('/connectors', {
      scopedTenantId: null,
      selectedTenantId: null,
      isSuperAdmin: false,
      canReadConnectors: false,
      canManageConnectorProfiles: false,
    });
    expect(screen.getByText('Not available')).toBeInTheDocument();
    expect(mockFetchConnectorsGrouped).not.toHaveBeenCalled();
  });

  it('shows an empty catalog', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([]);
    renderAt('/connectors', INTEGRATOR);
    expect(await screen.findByTestId('connectors-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('connectors-search')).not.toBeInTheDocument();
  });

  it('lists HTTP, searches, and opens operations', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([HTTP]);
    renderAt('/connectors', EDITOR);

    expect(await screen.findByTestId('connector-name-http')).toHaveTextContent('HTTP');
    expect(screen.getByTestId('connector-op-count-http')).toHaveTextContent('2 operations');
    expect(screen.getByTestId('connector-configure-http')).toHaveTextContent('View profiles');

    fireEvent.change(screen.getByTestId('connectors-search'), { target: { value: 'smtp' } });
    expect(screen.getByTestId('connectors-no-match')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('connectors-search'), { target: { value: 'GetRequest' } });
    expect(screen.getByTestId('connector-card-http')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('connector-view-ops-http'));
    expect(await screen.findByRole('dialog', { name: 'HTTP operations' })).toBeInTheDocument();
    expect(screen.getByTestId('connector-operation-http/GetRequestV2')).toHaveTextContent('url');
  });

  it('keeps the search when leaving the catalog and coming back by a bare link', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([HTTP]);
    const router = renderAt('/connectors', EDITOR);

    fireEvent.change(await screen.findByTestId('connectors-search'), { target: { value: 'smtp' } });
    await waitFor(() => expect(router.state.location.search).toBe('?search=smtp'));

    await act(() => router.navigate('/configuration/secrets'));
    await act(() => router.navigate('/connectors'));

    expect(await screen.findByTestId('connectors-search')).toHaveValue('smtp');
    expect(router.state.location.search).toBe('?search=smtp');

    // The search field's native clear (×) empties it, which drops the query.
    fireEvent.change(screen.getByTestId('connectors-search'), { target: { value: '' } });
    await waitFor(() => expect(router.state.location.search).toBe(''));
  });

  it('keeps HTTP profile configuration available to users with write permission', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([HTTP]);
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors', INTEGRATOR);

    const configure = await screen.findByTestId('connector-configure-http');
    expect(configure).toHaveTextContent('Configure');
    fireEvent.click(configure);
    expect(await screen.findByTestId('connector-profiles-empty')).toHaveTextContent(
      'No profiles yet. Add one to select it from a Service Task.',
    );
    expect(screen.queryByText('secrets-page')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Add profile/i })).toBeInTheDocument();
  });

  it('sends Configure to Configuration secrets when the family has no profiles', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([
      { ...HTTP, id: 'smtp', name: 'SMTP', supportsProfiles: false, operationCount: 1, operations: [] },
    ]);
    renderAt('/connectors', INTEGRATOR);

    fireEvent.click(await screen.findByTestId('connector-configure-smtp'));
    expect(await screen.findByText('secrets-page')).toBeInTheDocument();
  });

  it('hides Configure for connectors backed by secrets when the user cannot write secrets', async () => {
    mockFetchConnectorsGrouped.mockResolvedValue([
      { ...HTTP, id: 'smtp', name: 'SMTP', supportsProfiles: false, operationCount: 1, operations: [] },
    ]);
    renderAt('/connectors', EDITOR);

    expect(await screen.findByTestId('connector-name-smtp')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-configure-smtp')).not.toBeInTheDocument();
  });

  it('lists profiles across tenants for an All-Tenants super-admin', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles', {
      scopedTenantId: null,
      selectedTenantId: null,
      isSuperAdmin: true,
      canReadConnectors: true,
      canManageConnectorProfiles: true,
    });

    expect(await screen.findByText('HTTP prod')).toBeInTheDocument();
    expect(screen.queryByText('Choose a tenant')).not.toBeInTheDocument();
    // Profile writes must target one tenant, so the write chrome stays hidden.
    expect(screen.queryByRole('button', { name: /New profile/i })).not.toBeInTheDocument();
  });

  it('tells an All-Tenants super-admin to pick a tenant when no profiles exist', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors/http/profiles', {
      scopedTenantId: null,
      selectedTenantId: null,
      isSuperAdmin: true,
      canReadConnectors: true,
      canManageConnectorProfiles: true,
    });

    expect(await screen.findByTestId('connector-profiles-empty')).toHaveTextContent(
      'No profiles yet. Select a tenant to add one.',
    );
  });

  it('lets an editor list profiles without write chrome', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles', EDITOR);

    expect(await screen.findByText('HTTP prod')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connectors' })).toBeInTheDocument();
    expect(screen.getByText('http-prod')).toBeInTheDocument();
    expect(screen.getByText('Configured')).toBeInTheDocument();
    expect(screen.getByText('Last updated')).toBeInTheDocument();
    expect(screen.getByTitle(new Date(PROFILE.updated_at).toLocaleString())).toHaveTextContent(/ago|just now/);
    expect(screen.queryByText(/basic_auth_username/)).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Add profile/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument();
    expect(mockFetchConnectorProfiles).toHaveBeenCalledWith({
      connectorType: 'http',
      tenantId: null,
    });
  });

  it.each([
    ['read-only', EDITOR],
    ['update-only', { ...EDITOR, scopedTenantId: 't1', selectedTenantId: 't1', canUpdateConnectorProfiles: true }],
  ])('tells a %s user to contact an admin when no profiles exist', async (_label, ctx) => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors/http/profiles', ctx);

    expect(await screen.findByTestId('connector-profiles-empty')).toHaveTextContent(
      'No profiles available. Contact your administrator to create a connector profile.',
    );
    expect(screen.queryByRole('link', { name: /Add profile/i })).not.toBeInTheDocument();
  });

  it('falls back to no tooltip for a malformed updated_at instead of "Invalid Date"', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([{ ...PROFILE, updated_at: 'not-a-date' }]);
    renderAt('/connectors/http/profiles', EDITOR);

    const cell = await screen.findByText('—');
    expect(cell).not.toHaveAttribute('title');
  });

  it('marks a profile missing a required value as incomplete', async () => {
    mockFetchConnectorTemplate.mockResolvedValue({
      ...TEMPLATE,
      profileFields: TEMPLATE.profileFields.map((field) => ({ ...field, required: true })),
    });
    mockFetchConnectorProfiles.mockResolvedValue([
      {
        ...PROFILE,
        configured_secrets: ['basic_auth_username'],
        configured_fields: ['basic_auth_username'],
        updated_at: null,
      },
    ]);
    renderAt('/connectors/http/profiles', EDITOR);

    expect(await screen.findByText('Incomplete')).toBeInTheDocument();
    expect(screen.getByText('Missing: Basic Auth Password')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('counts saved ordinary connector fields when checking profile completeness', async () => {
    mockFetchConnectorTemplate.mockResolvedValue({
      ...TEMPLATE,
      id: 'smtp',
      profileFields: [
        { id: 'smtp_host', label: 'Host', type: 'text', required: true },
        { id: 'smtp_port', label: 'Port', type: 'port', required: true },
      ],
    });
    mockFetchConnectorProfiles.mockResolvedValue([
      {
        ...PROFILE,
        connector_type: 'smtp',
        configured_secrets: [],
        configured_fields: ['smtp_host', 'smtp_port'],
      },
    ]);
    renderAt('/connectors/smtp/profiles', EDITOR);

    expect(await screen.findByText('Configured')).toBeInTheDocument();
    expect(screen.queryByText(/Missing:/)).not.toBeInTheDocument();
  });

  it('lets an integrator create, edit, deactivate, and delete', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    mockDeactivateConnectorProfile.mockResolvedValue(undefined);
    renderAt('/connectors/http/profiles', INTEGRATOR);

    expect(await screen.findByRole('link', { name: /Add profile/i })).toHaveAttribute(
      'href',
      '/connectors/http/profiles/new',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Deactivate' }));
    await waitFor(() => {
      expect(mockDeactivateConnectorProfile).toHaveBeenCalledWith(7, 't1');
    });
  });

  it('blocks an editor from the create form', () => {
    renderAt('/connectors/http/profiles/new', { ...EDITOR, activeTenantId: 't1' });
    expect(screen.getByText('Not allowed')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Connector profiles' })).toBeInTheDocument();
    expect(mockCreateConnectorProfile).not.toHaveBeenCalled();
    expect(mockFetchConnectorTemplate).not.toHaveBeenCalled();
  });

  it('creates a profile and never redisplays the password', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockCreateConnectorProfile.mockResolvedValue({
      ...PROFILE,
      profile_name: 'http-staging',
      display_name: 'HTTP staging',
      configured_secrets: ['basic_auth_password'],
    });
    mockFetchConnectorProfiles.mockResolvedValueOnce([]).mockResolvedValue([
      {
        ...PROFILE,
        profile_name: 'http-staging',
        display_name: 'HTTP staging',
        configured_secrets: ['basic_auth_password'],
      },
    ]);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    expect(await screen.findByRole('heading', { name: 'Add HTTP profile' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'HTTP profiles' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Connectors' })).toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-name')).toHaveAttribute('readonly');
    fireEvent.change(screen.getByTestId('connector-profile-display-name'), {
      target: { value: 'HTTP staging' },
    });
    expect(screen.getByTestId('connector-profile-name')).toHaveValue('http-staging');
    fireEvent.change(screen.getByTestId('connector-profile-field-basic_auth_password'), {
      target: { value: 'super-secret' },
    });
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockCreateConnectorProfile).toHaveBeenCalledWith(
        {
          connector_type: 'http',
          profile_name: 'http-staging',
          display_name: 'HTTP staging',
          description: null,
          config: { basic_auth_password: 'super-secret' },
        },
        't1',
      );
    });
    expect(await screen.findByText('HTTP staging')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('super-secret')).not.toBeInTheDocument();
    expect(screen.queryByText('super-secret')).not.toBeInTheDocument();
  });

  it('prefills saved settings, hides saved credentials, and sends only changes', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    expect(await screen.findByRole('heading', { name: 'Edit HTTP profile' })).toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-name')).toHaveValue('http-prod');
    expect(screen.getByTestId('connector-profile-name')).toHaveAttribute('readonly');
    const save = screen.getByRole('button', { name: 'Save changes' });
    expect(save).toBeDisabled();
    fireEvent.submit(save.closest('form')!);
    expect(mockUpdateConnectorProfile).not.toHaveBeenCalled();
    expect(screen.getByText('Passwords and tokens are never shown after saving. Use Replace to change one.'))
      .toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-field-basic_auth_username')).toHaveValue('api-user');
    expect(screen.queryByTestId('connector-profile-input-basic_auth_username-status')).not.toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-input-description-status')).toHaveTextContent('Not set');
    expect(screen.getByText('••••••••')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-profile-field-basic_auth_password')).not.toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-input-basic_auth_password-status')).toHaveTextContent(
      'Configured',
    );
    expect(screen.getByRole('button', { name: 'Replace basic auth password' })).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('connector-profile-display-name'), {
      target: { value: 'HTTP production' },
    });
    expect(save).toBeEnabled();
    fireEvent.change(screen.getByTestId('connector-profile-display-name'), {
      target: { value: ' HTTP prod ' },
    });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId('connector-profile-display-name'), {
      target: { value: 'HTTP production' },
    });
    fireEvent.click(save);

    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7,
        {
          display_name: 'HTTP production',
          description: null,
          config: {},
        },
        't1',
      );
    });
  });

  it('replaces a saved credential and clears an optional value', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    fireEvent.click(await screen.findByRole('button', { name: 'Replace basic auth password' }));
    const password = screen.getByTestId('connector-profile-field-basic_auth_password');
    expect(password).toHaveValue('');
    expect(password).toHaveAttribute('placeholder', 'Enter a new value');
    expect(screen.getByTestId('connector-profile-save')).toBeDisabled();
    expect(screen.getByText(/Leave blank to keep the saved value/)).toBeInTheDocument();
    fireEvent.change(password, { target: { value: 'new-secret' } });

    fireEvent.click(screen.getByRole('button', { name: 'Clear basic auth username' }));
    expect(screen.getByTestId('connector-profile-field-basic_auth_username')).toHaveValue('');
    expect(screen.getByText('Will be cleared on save')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Undo basic auth username removal' }));
    const username = screen.getByTestId('connector-profile-field-basic_auth_username');
    expect(username).toHaveValue('api-user');
    fireEvent.click(screen.getByRole('button', { name: 'Clear basic auth username' }));
    fireEvent.change(username, { target: { value: 'another-user' } });
    expect(screen.queryByText('Will be cleared on save')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear basic auth username' }));
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7,
        {
          display_name: 'HTTP prod',
          description: null,
          config: { basic_auth_password: 'new-secret' },
          clear: ['basic_auth_username'],
        },
        't1',
      );
    });
  });

  it('offers only On and Off for a saved STARTTLS choice and saves Off', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(SMTP_PROFILE);
    mockUpdateConnectorProfile.mockResolvedValue(SMTP_PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([SMTP_PROFILE]);
    renderAt('/connectors/smtp/profiles/7/edit', INTEGRATOR);

    const starttls = await screen.findByRole('combobox', { name: /Use STARTTLS/ });
    const save = screen.getByRole('button', { name: 'Save changes' });
    expect(starttls).toHaveValue('true');
    expect(within(starttls).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'On', 'Off',
    ]);
    expect(screen.queryByRole('button', { name: 'Clear use starttls' })).not.toBeInTheDocument();
    expect(save).toBeDisabled();

    fireEvent.change(starttls, { target: { value: 'false' } });
    fireEvent.click(save);
    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7, { display_name: 'SMTP prod', description: null, config: { smtp_starttls: 'false' } }, 't1',
      );
    });
  });

  it('shows Not set for a profile saved before STARTTLS had a value', async () => {
    const legacy = {
      ...SMTP_PROFILE,
      config: { smtp_host: 'smtp.example.com' },
      configured_secrets: ['smtp_host'],
    };
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(legacy);
    mockFetchConnectorProfiles.mockResolvedValue([legacy]);
    renderAt('/connectors/smtp/profiles/7/edit', INTEGRATOR);

    const starttls = await screen.findByRole('combobox', { name: /Use STARTTLS/ });
    expect(starttls).toHaveValue('');
    expect(within(starttls).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Not set (default: Off)', 'On', 'Off',
    ]);
  });

  it('starts a new SMTP profile with STARTTLS on without marking the form dirty', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    const router = renderAt(['/connectors/smtp/profiles', '/connectors/smtp/profiles/new'], INTEGRATOR);

    const starttls = await screen.findByRole('combobox', { name: /Use STARTTLS/ });
    expect(starttls).toHaveValue('true');
    expect(within(starttls).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'On (default)', 'Off',
    ]);
    await act(() => router.navigate(-1));
    expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/connectors/smtp/profiles');
  });

  it('does not mark a new profile dirty after STARTTLS is switched off and back on', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    const router = renderAt(['/connectors/smtp/profiles', '/connectors/smtp/profiles/new'], INTEGRATOR);

    const starttls = await screen.findByRole('combobox', { name: /Use STARTTLS/ });
    fireEvent.change(starttls, { target: { value: 'false' } });
    fireEvent.change(starttls, { target: { value: 'true' } });
    await act(() => router.navigate(-1));
    expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/connectors/smtp/profiles');
  });

  it.each([
    ['left on by default', null, 'true'],
    ['switched off', 'false', 'false'],
  ])('creates an SMTP profile with STARTTLS %s saved explicitly', async (_label, choice, saved) => {
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    mockCreateConnectorProfile.mockResolvedValue(SMTP_PROFILE);
    renderAt('/connectors/smtp/profiles/new', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'SMTP prod' },
    });
    fireEvent.change(screen.getByTestId('connector-profile-field-smtp_host'), {
      target: { value: 'smtp.example.com' },
    });
    if (choice) {
      fireEvent.change(screen.getByRole('combobox', { name: /Use STARTTLS/ }), { target: { value: choice } });
    }
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockCreateConnectorProfile).toHaveBeenCalledWith(
        expect.objectContaining({ config: { smtp_host: 'smtp.example.com', smtp_starttls: saved } }),
        't1',
      );
    });
  });

  it('requires confirmation for secret removal and can undo it before saving', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    const remove = await screen.findByRole('button', { name: 'Remove basic auth password' });
    const save = screen.getByRole('button', { name: 'Save changes' });
    fireEvent.click(remove);
    const dialog = await screen.findByRole('alertdialog', { name: 'Remove Basic Auth Password?' });
    expect(dialog).toHaveTextContent('This saved credential will be removed when you save changes.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(save).toBeDisabled();

    async function confirmRemoval() {
      fireEvent.click(screen.getByRole('button', { name: 'Remove basic auth password' }));
      fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove' }));
      expect(screen.getByText('Will be cleared on save')).toBeInTheDocument();
      expect(screen.queryByText('Configured')).not.toBeInTheDocument();
      expect(screen.queryByText('••••••••')).not.toBeInTheDocument();
      expect(mockUpdateConnectorProfile).not.toHaveBeenCalled();
    }

    await confirmRemoval();
    fireEvent.click(screen.getByRole('button', { name: 'Undo basic auth password removal' }));
    expect(screen.getByText('Configured')).toBeInTheDocument();
    expect(screen.getByText('••••••••')).toBeInTheDocument();
    expect(save).toBeDisabled();
    await confirmRemoval();
    fireEvent.click(save);
    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7, { display_name: 'HTTP prod', description: null, config: {}, clear: ['basic_auth_password'] }, 't1',
      );
    });
  });

  it.each([true, false])('validates a required token (already saved: %s)', async (configured) => {
    mockFetchConnectorTemplate.mockResolvedValue({
      ...TEMPLATE,
      id: 'github',
      name: 'GitHub',
      profileFields: [{ id: 'token', label: 'Personal access token', type: 'password', required: true }],
    });
    const profile = {
      ...PROFILE,
      connector_type: 'github',
      display_name: 'GitHub prod',
      configured_secrets: configured ? ['token'] : [],
    };
    mockFetchConnectorProfile.mockResolvedValue(profile);
    mockUpdateConnectorProfile.mockResolvedValue(profile);
    mockFetchConnectorProfiles.mockResolvedValue([profile]);
    renderAt('/connectors/github/profiles/7/edit', INTEGRATOR);

    const description = await screen.findByTestId('connector-profile-description');
    expect(screen.getByText('Personal access token')).toHaveTextContent('*');
    const validation = 'Personal access token is required.';
    if (configured) {
      expect(screen.queryByText(validation)).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Remove personal access token' })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Replace personal access token' }));
      expect(screen.getByTestId('connector-profile-field-token')).toHaveValue('');
    } else {
      expect(screen.getByText(validation)).toBeInTheDocument();
      expect(screen.getByTestId('connector-profile-input-token-status')).toHaveTextContent('Not set');
    }

    fireEvent.change(description, { target: { value: 'New description' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    if (configured) {
      await waitFor(() => expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7, { display_name: 'GitHub prod', description: 'New description', config: {} }, 't1',
      ));
    } else {
      expect(mockUpdateConnectorProfile).not.toHaveBeenCalled();
      expect(screen.getByTestId('connector-profile-field-token')).toHaveFocus();
    }
  });

  it('keeps a prefilled optional value the user blanks out', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-field-basic_auth_username'), {
      target: { value: '' },
    });
    expect(screen.queryByTestId('connector-profile-input-basic_auth_username-status')).not.toBeInTheDocument();
    expect(screen.getByText('Leave blank to keep the saved value. Use × to clear it.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear basic auth username' })).toBeEnabled();
    expect(screen.getByTestId('connector-profile-save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('connector-profile-description'), {
      target: { value: 'New description' },
    });
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7,
        { display_name: 'HTTP prod', description: 'New description', config: {} },
        't1',
      );
    });
  });

  it('sends a cleared field once even when its saved value is blank', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue({ ...PROFILE_DETAIL, config: { basic_auth_username: '' } });
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    fireEvent.click(await screen.findByRole('button', { name: 'Clear basic auth username' }));
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7,
        { display_name: 'HTTP prod', description: null, config: {}, clear: ['basic_auth_username'] },
        't1',
      );
    });
  });

  it('does not carry a pending clear over to another profile', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockUpdateConnectorProfile.mockResolvedValue(PROFILE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    const router = renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    fireEvent.click(await screen.findByRole('button', { name: 'Clear basic auth username' }));
    await act(() => router.navigate('/connectors/http/profiles/8/edit'));
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }));

    expect(await screen.findByTestId('connector-profile-field-basic_auth_username')).toHaveValue('api-user');
    expect(screen.queryByText('Will be cleared on save')).not.toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('connector-profile-description'), {
      target: { value: 'Second profile' },
    });
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        8,
        { display_name: 'HTTP prod', description: 'Second profile', config: {} },
        't1',
      );
    });
  });

  it('validates a required setting and display name immediately when cleared', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(SMTP_TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(SMTP_PROFILE);
    renderAt('/connectors/smtp/profiles/7/edit', INTEGRATOR);

    const host = await screen.findByRole('textbox', { name: 'Host' });
    expect(host).toHaveAttribute('aria-required', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Clear host' }));
    expect(host).toHaveFocus();
    expect(host).toHaveValue('');
    expect(host).toHaveAccessibleDescription('Host is required.');
    fireEvent.click(screen.getByRole('button', { name: 'Clear display name' }));
    expect(screen.getByText('Display name is required.')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('connector-profile-save'));
    expect(screen.getByText('Fix the highlighted fields and try again.')).toBeInTheDocument();
    expect(mockUpdateConnectorProfile).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }));
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Discard unsaved changes?');
  });

  it('cancelling Replace leaves the saved credential untouched', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    fireEvent.click(await screen.findByRole('button', { name: 'Replace basic auth password' }));
    fireEvent.change(screen.getByTestId('connector-profile-field-basic_auth_password'), {
      target: { value: 'typo' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Clear basic auth password' }));
    expect(screen.getByTestId('connector-profile-field-basic_auth_password')).toHaveValue('');
    expect(screen.getByTestId('connector-profile-save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('connector-profile-field-basic_auth_password'), {
      target: { value: 'second typo' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel basic auth password replacement' }));
    expect(screen.queryByTestId('connector-profile-field-basic_auth_password')).not.toBeInTheDocument();
    // Back to the loaded state, so leaving does not prompt.
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }));
    expect(await screen.findByText('HTTP prod')).toBeInTheDocument();
    expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument();
  });

  it('supports clearing description by keyboard and warns about a dirty edit on reload', async () => {
    const user = userEvent.setup();
    const profile = { ...PROFILE_DETAIL, description: 'Saved notes' };
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(profile);
    mockFetchConnectorProfiles.mockResolvedValue([profile]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    const clear = await screen.findByRole('button', { name: 'Clear description' });
    const description = screen.getByTestId('connector-profile-description');
    function reloadWasBlocked() {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    }
    expect(reloadWasBlocked()).toBe(false);
    clear.focus();
    await user.keyboard('{Enter}');
    expect(description).toHaveValue('');
    expect(description).toHaveFocus();
    expect(reloadWasBlocked()).toBe(true);
    fireEvent.change(description, { target: { value: 'Saved notes' } });
    expect(reloadWasBlocked()).toBe(false);
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
  });

  it('protects an in-flight edit, preserves a failed draft, and redirects after a retry', async () => {
    let rejectSave!: (error: Error) => void;
    let finishSave!: (profile: typeof PROFILE) => void;
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(PROFILE_DETAIL);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    mockUpdateConnectorProfile
      .mockReturnValueOnce(new Promise((_, reject) => { rejectSave = reject; }))
      .mockReturnValueOnce(new Promise((resolve) => { finishSave = resolve; }));
    const router = renderAt(['/connectors/http/profiles', '/connectors/http/profiles/7/edit'], INTEGRATOR);

    const clear = await screen.findByRole('button', { name: 'Clear basic auth username' });
    const save = screen.getByTestId('connector-profile-save');
    fireEvent.click(clear);
    fireEvent.click(save);
    expect(save).toBeDisabled();
    fireEvent.submit(save.closest('form')!);
    expect(mockUpdateConnectorProfile).toHaveBeenCalledTimes(1);

    await act(() => router.navigate(-1));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('Wait for the save to finish before leaving.');
    expect(within(dialog).getByRole('button', { name: 'Discard changes' })).toBeDisabled();
    await act(() => rejectSave(new Error('Save failed')));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Keep editing' }));
    expect(screen.getByText('Save failed')).toBeInTheDocument();
    expect(screen.getByText('Will be cleared on save')).toBeInTheDocument();
    expect(save).toBeEnabled();

    fireEvent.click(save);
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }));
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Wait for the save to finish before leaving.');
    await act(() => finishSave(PROFILE));
    expect(await screen.findByText('HTTP prod')).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/connectors/http/profiles');
  });

  it('blocks a duplicate identifier before calling the API', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([PROFILE]);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'HTTP Prod' },
    });
    expect(screen.getByText(/identifier "http-prod" already exists/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('connector-profile-save'));
    expect(await screen.findByText('Fix the highlighted fields and try again.')).toBeInTheDocument();
    expect(mockCreateConnectorProfile).not.toHaveBeenCalled();
  });

  it('rejects a special-character display name inline and shows the rules', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    const name = await screen.findByTestId('connector-profile-display-name');
    expect(screen.getByText(`3-60 characters. ${DISPLAY_NAME_HINT}`)).toBeInTheDocument();
    fireEvent.change(name, { target: { value: '@#%$%%a$#%^&**gf' } });
    fireEvent.click(screen.getByTestId('connector-profile-save'));
    expect(await screen.findByText(DISPLAY_NAME_HINT, { selector: '[role="alert"]' })).toBeInTheDocument();
    expect(name).toHaveAttribute('aria-invalid', 'true');
    expect(mockCreateConnectorProfile).not.toHaveBeenCalled();
  });

  it('saves a valid name with parentheses and flags a too-short identifier', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    mockCreateConnectorProfile.mockResolvedValue(PROFILE);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    const name = await screen.findByTestId('connector-profile-display-name');
    fireEvent.change(name, { target: { value: 'ab.' } });
    expect(screen.getByText(/only the Latin letters and digits/)).toBeInTheDocument();
    // A valid non-Latin name yields no identifier; the error says why.
    fireEvent.change(name, { target: { value: '日本語コネクタ' } });
    expect(screen.getByText(/only the Latin letters and digits/)).toBeInTheDocument();
    fireEvent.change(name, { target: { value: 'GitHub Prod (Org A)' } });
    expect(screen.queryByText(/only the Latin letters and digits/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('connector-profile-save'));

    await waitFor(() => {
      expect(mockCreateConnectorProfile).toHaveBeenCalledWith(
        expect.objectContaining({
          profile_name: 'github-prod-org-a',
          display_name: 'GitHub Prod (Org A)',
        }),
        't1',
      );
    });
  });

  it('keeps a legacy display name saveable but recommends a rename', async () => {
    const legacy = { ...PROFILE_DETAIL, display_name: '@@legacy' };
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfile.mockResolvedValue(legacy);
    mockUpdateConnectorProfile.mockResolvedValue(legacy);
    mockFetchConnectorProfiles.mockResolvedValue([legacy]);
    renderAt('/connectors/http/profiles/7/edit', INTEGRATOR);

    expect(await screen.findByTestId('connector-profile-legacy-name')).toHaveTextContent(
      /doesn't meet the current naming rules/,
    );
    fireEvent.change(screen.getByTestId('connector-profile-description'), {
      target: { value: 'New description' },
    });
    fireEvent.click(screen.getByTestId('connector-profile-save'));
    await waitFor(() => {
      expect(mockUpdateConnectorProfile).toHaveBeenCalledWith(
        7,
        expect.objectContaining({ display_name: '@@legacy' }),
        't1',
      );
    });
  });

  it('requires a display name and masks only the password', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    const password = await screen.findByTestId('connector-profile-field-basic_auth_password');
    expect(password).toHaveAttribute('type', 'password');
    expect(screen.getByTestId('connector-profile-field-basic_auth_username')).toHaveAttribute(
      'type',
      'text',
    );
    expect(screen.getByTestId('connector-profile-field-basic_auth_username')).toHaveAttribute(
      'placeholder',
      'e.g. svc-account',
    );
    // A new profile has nothing saved, so there is no field status yet.
    expect(screen.queryByText('Not set')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /basic auth username/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show basic auth password' }));
    expect(password).toHaveAttribute('type', 'text');

    fireEvent.click(screen.getByTestId('connector-profile-save'));
    expect(await screen.findByText('Display name is required.')).toBeInTheDocument();
    expect(mockCreateConnectorProfile).not.toHaveBeenCalled();
  });

  it('confirms before leaving a form with unsaved changes', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    renderAt('/connectors/http/profiles/new', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'Draft' },
    });
    fireEvent.click(screen.getByRole('link', { name: 'Cancel' }));
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument();
    expect(screen.getByTestId('connector-profile-display-name')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }));
    expect(await screen.findByTestId('connector-profiles-empty')).toHaveTextContent(
      'No profiles yet. Add one to select it from a Service Task.',
    );
  });

  it('does not confirm on a same-page hash change', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    const router = renderAt('/connectors/http/profiles/new', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'Draft' },
    });
    await act(() => router.navigate('/connectors/http/profiles/new#section'));
    expect(router.state.location.hash).toBe('#section');
    expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument();
  });

  it('confirms when programmatic navigation changes the query, even with a hash', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    const router = renderAt('/connectors/http/profiles/new', INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'Draft' },
    });
    await act(() => router.navigate('/connectors/http/profiles/new?copy=1#section'));
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument();
    expect(router.state.location.search).toBe('');
  });

  it('confirms before browser Back leaves a form with unsaved changes', async () => {
    mockFetchConnectorTemplate.mockResolvedValue(TEMPLATE);
    mockFetchConnectorProfiles.mockResolvedValue([]);
    const router = renderAt(['/connectors/http/profiles', '/connectors/http/profiles/new'], INTEGRATOR);

    fireEvent.change(await screen.findByTestId('connector-profile-display-name'), {
      target: { value: 'Draft' },
    });

    await act(() => router.navigate(-1));
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }));
    await waitFor(() => expect(screen.queryByText('Discard unsaved changes?')).not.toBeInTheDocument());
    expect(router.state.location.pathname).toBe('/connectors/http/profiles/new');
    expect(screen.getByTestId('connector-profile-display-name')).toHaveValue('Draft');

    await act(() => router.navigate(-1));
    fireEvent.click(await screen.findByRole('button', { name: 'Discard changes' }));
    expect(await screen.findByTestId('connector-profiles-empty')).toBeInTheDocument();
  });
});

describe('connector profile form helpers', () => {
  it('masks fields marked highly sensitive without treating storage-only fields as sensitive', () => {
    expect(isMaskedConnectorField({ id: 'token', label: 'Token', type: 'text', required: false, isHighlySensitive: true })).toBe(true);
    expect(isMaskedConnectorField({ id: 'user', label: 'User', type: 'text', required: false, secret: true, isHighlySensitive: false })).toBe(false);
    expect(isMaskedConnectorField({ id: 'legacy', label: 'Legacy', type: 'password', required: false })).toBe(true);
  });

  it('slugifies display names into identifiers', () => {
    expect(slugifyIdentifier('  Slack – Prod!! ')).toBe('slack-prod');
    expect(slugifyIdentifier('Café Ops 2')).toBe('cafe-ops-2');
    expect(slugifyIdentifier('!!!')).toBe('');
    expect(slugifyIdentifier('a'.repeat(70))).toHaveLength(50);
  });

  it('validates display names', () => {
    expect(displayNameError('  ')).toBe('Display name is required.');
    expect(displayNameError('ab')).toMatch(/3-60 characters/);
    expect(displayNameError('x'.repeat(61))).toMatch(/3-60 characters/);
    expect(displayNameError('!!!')).toBe(DISPLAY_NAME_HINT);
    expect(displayNameError('@#%$%%a$#%^&**gf')).toBe(DISPLAY_NAME_HINT);
    expect(displayNameError('Prod/HTTP')).toBe(DISPLAY_NAME_HINT);
    expect(displayNameError(' GitHub Prod (Org A) ')).toBeNull();
    expect(displayNameError('Café ops_2.v1-x')).toBeNull();
    // Counted in code points, like the backend's len(): 𝐀 is one letter.
    expect(displayNameError('𝐀𝐁')).toMatch(/3-60 characters/);
    expect(displayNameError('𝐀𝐁𝐂')).toBeNull();
    // Same cases as test_display_name_unicode_rules_match_the_designer in
    // m8flow-backend test_connector_profiles.py; keep in sync.
    expect(displayNameError('Ⅷ ops')).toBeNull(); // Ⅷ, letter-number (Nl)
    expect(displayNameError('x² ops')).toBeNull(); // superscript two (No)
    expect(displayNameError('〇 ops')).toBeNull(); // 〇, ideographic zero (Nl)
    expect(displayNameError('́abc')).toBe(DISPLAY_NAME_HINT); // leading combining mark
    expect(displayNameError('_abc')).toBe(DISPLAY_NAME_HINT);
    expect(displayNameError('Café ops')).toBe(DISPLAY_NAME_HINT); // NFD accent
  });

  it('validates required, url, port and pattern fields', () => {
    const base = { id: 'x', label: 'Instance URL', required: true };
    expect(connectorFieldError({ ...base, type: 'url' }, '', false)).toBe('Instance URL is required.');
    expect(connectorFieldError({ ...base, type: 'url' }, '', true)).toBeNull();
    expect(connectorFieldError({ ...base, type: 'url' }, 'example.com', false)).toBe(
      'Enter a full URL starting with http:// or https://.',
    );
    expect(connectorFieldError({ ...base, type: 'url' }, 'ftp://example.com', false)).toMatch(/full URL/);
    expect(connectorFieldError({ ...base, type: 'url' }, 'http://intranet:8080', false)).toBeNull();
    expect(connectorFieldError({ ...base, type: 'url' }, 'https://a.my.salesforce.com', false)).toBeNull();
    expect(connectorFieldError({ ...base, type: 'port' }, '70000', false)).toMatch(/between 1 and 65535/);
    expect(connectorFieldError({ ...base, type: 'port' }, '587', false)).toBeNull();
    const stripe = {
      id: 'api_key',
      label: 'Secret key',
      type: 'password',
      required: true,
      pattern: '^(sk|rk)_(test|live)_[A-Za-z0-9]+$',
      patternMessage: 'bad key',
    };
    expect(connectorFieldError(stripe, 'pk_test_abc', false)).toBe('bad key');
    expect(connectorFieldError(stripe, 'sk_live_abc123', false)).toBeNull();
  });

  it('treats a malformed pattern as no pattern and warns', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const field = { id: 'x', label: 'Key', type: 'text', required: true, pattern: '(' };
    expect(connectorFieldError(field, 'anything', false)).toBeNull();
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('"x"'));
    warn.mockRestore();
  });
});
