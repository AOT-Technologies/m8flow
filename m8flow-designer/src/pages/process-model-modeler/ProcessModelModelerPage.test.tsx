// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { forwardRef, useLayoutEffect, useImperativeHandle, useState, type Ref } from 'react';
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SessionFixtureContext } from '@/components/session/testSupport';
import { activeTenantFromContext, capabilitiesFromContext } from '@/components/session/testSupport';
import type { ProcessModelDetail } from '@/lib/api';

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
import type { BpmnCanvasConnectorProfilePicker } from './components/BpmnCanvas';
import type { DiagramCanvasHandle } from './components/DiagramCanvasHandle';

const canvasStub = vi.hoisted(() => ({
  onFetchConnectorProfiles: undefined as
    | ((connectorType: string) => Promise<BpmnCanvasConnectorProfilePicker>)
    | undefined,
  onLaunchCallActivityEditor: undefined as ((processId: string) => void) | undefined,
}));

vi.mock('./components/DiagramCanvas', () => ({
  DiagramCanvas: forwardRef(function DiagramCanvasStub(
    {
      xml,
      onDirtyChange,
      onFetchConnectorProfiles,
      onLaunchCallActivityEditor,
    }: {
      xml: string;
      onDirtyChange?: (dirty: boolean) => void;
      onFetchConnectorProfiles?: (connectorType: string) => Promise<BpmnCanvasConnectorProfilePicker>;
      onLaunchCallActivityEditor?: (processId: string) => void;
    },
    ref: Ref<DiagramCanvasHandle>,
  ) {
    const [draft, setDraft] = useState(xml);
    // Finish importing the XML before the test can edit the canvas. A passive
    // effect can otherwise reset the draft after the first change under load.
    useLayoutEffect(() => setDraft(xml), [xml]);
    canvasStub.onFetchConnectorProfiles = onFetchConnectorProfiles;
    canvasStub.onLaunchCallActivityEditor = onLaunchCallActivityEditor;
    useImperativeHandle(ref, () => ({
      saveXML: async () => ({ xml: draft, baseline: draft }),
      markSaved: () => {
        onDirtyChange?.(false);
        return false;
      },
    }));
    return (
      <div>
        <textarea aria-label="Canvas draft" value={draft} onChange={(event) => {
          setDraft(event.target.value);
          onDirtyChange?.(true);
        }} />
        <button type="button" onClick={() => onDirtyChange?.(true)}>
          Mark dirty
        </button>
        <button
          type="button"
          onClick={() => onLaunchCallActivityEditor?.('Process_simple_call_child')}
        >
          Open called process
        </button>
        canvas-ready
      </div>
    );
  }),
}));

import ProcessModelModelerPage from './ProcessModelModelerPage';

const FILE_XML = '<bpmn:definitions />';
const DETAIL: ProcessModelDetail = {
  id: 'finance/invoice-approval',
  tenant_id: 'tenant-a',
  display_name: 'Invoice Approval',
  description: '',
  group_id: 'finance',
  group_display_name: 'Finance',
  last_run_at: null,
  running_now: 0,
  status: 'published',
  runs_30d: 0,
  recent_instances: [],
  timer_start_schedules: [],
  files: [
    {
      name: 'invoice-approval.bpmn',
      size_bytes: 24,
      updated_at: new Date(1_700_000_000 * 1000).toISOString(),
      primary: true,
    },
    {
      name: 'notes.md',
      size_bytes: 12,
      updated_at: new Date(1_700_000_000 * 1000).toISOString(),
      primary: false,
    },
  ],
};

const CHILD_DETAIL = {
  ...DETAIL,
  id: 'children/call-child',
  display_name: 'Call Child',
  files: [
    {
      name: 'call-child.bpmn',
      size_bytes: 24,
      updated_at: new Date(1_700_000_000 * 1000).toISOString(),
      primary: true,
    },
  ],
};

function jsonResponse(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function stubFetch(detail = DETAIL, models: unknown[] = []) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (url.includes('/files/') && method === 'GET') {
      return { ok: true, status: 200, text: async () => FILE_XML, json: async () => ({}) };
    }
    if (url.includes('/files/') && method === 'DELETE') {
      return jsonResponse({});
    }
    if (url.includes('/files') && method === 'POST') {
      return jsonResponse({ name: 'extra.bpmn', size_bytes: 1, updated_at: new Date(1000).toISOString() });
    }
    if (url.includes('/connectors-grouped')) {
      return jsonResponse([]);
    }
    if (url.includes('/connector-templates/http')) {
      return jsonResponse({
        id: 'http',
        name: 'HTTP',
        description: '',
        supportsProfiles: true,
        profileFields: [
          { id: 'basic_auth_username', label: 'Basic Auth Username' },
          { id: 'basic_auth_password', label: 'Basic Auth Password' },
        ],
      });
    }
    if (url.includes('/connector-profiles')) {
      return jsonResponse([
        {
          id: 1,
          connector_type: 'http',
          profile_name: 'http-prod',
          display_name: 'HTTP prod',
          description: null,
          config: {},
          configured_secrets: ['basic_auth_username', 'basic_auth_password'],
          is_active: true,
        },
      ]);
    }
    if (url.includes('/process-models/children:call-child')) {
      return jsonResponse(CHILD_DETAIL);
    }
    if (url.includes('/process-models/finance:invoice-approval') && method === 'PUT') {
      return jsonResponse({
        id: detail.id,
        display_name: detail.display_name,
        description: detail.description,
        group_id: detail.group_id,
        group_display_name: detail.group_display_name,
      });
    }
    if (url.includes('/process-models/finance:invoice-approval')) {
      return jsonResponse(detail);
    }
    if (url.includes('/process-models')) {
      return jsonResponse(models);
    }
    return jsonResponse({});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderModeler(
  context: SessionFixtureContext,
  path = '/processes/finance:invoice-approval/modeler/invoice-approval.bpmn',
) {
  mockUseActiveTenant.mockReturnValue(activeTenantFromContext(context));
  mockUseCapabilities.mockReturnValue(capabilitiesFromContext(context));
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<Outlet context={context} />}>
          <Route
            path="/processes/finance:invoice-approval/modeler/simple-call-child.bpmn"
            element={<p>called-child-file</p>}
          />
          <Route
            path="/processes/:processModelId/modeler/:fileName"
            element={<ProcessModelModelerPage />}
          />
          <Route path="/processes/:processModelId" element={<p>overview</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

const EDITOR_CONTEXT: SessionFixtureContext = {
  scopedTenantId: null,
  selectedTenantId: null,
  isSuperAdmin: false,
  canManageProcesses: true,
  canManageProcessModels: true,
  canReadConnectors: true,
  canManageConnectorProfiles: false,
};

describe('ProcessModelModelerPage file chrome', () => {
  it('keeps the canvas and unsaved XML after a network save failure and allows deliberate retry', async () => {
    const fetchMock = stubFetch();
    const defaultFetch = fetchMock.getMockImplementation()!;
    let saves = 0;
    fetchMock.mockImplementation(async (input, init) => {
      if (String(input).includes('/files/') && init?.method === 'PUT') {
        saves += 1;
        if (saves === 1) throw new TypeError('Failed to fetch');
        return jsonResponse({});
      }
      return defaultFetch(input, init);
    });
    renderModeler(EDITOR_CONTEXT);
    const draft = await screen.findByLabelText('Canvas draft');
    const unsavedXml = '<bpmn:definitions>unsaved</bpmn:definitions>';
    fireEvent.change(draft, { target: { value: unsavedXml } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to connect.');
    expect(screen.getByLabelText('Canvas draft')).toBe(draft);
    expect(draft).toHaveValue(unsavedXml);
    const unload = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    window.dispatchEvent(new Event('online'));
    expect(saves).toBe(1);
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }));
    await waitFor(() => expect(saves).toBe(2));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(draft).toHaveValue(unsavedXml);
    const saved = fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT');
    expect(saved[0][1]?.body).toBe(unsavedXml);
    expect(saved[1][1]?.body).toBe(saved[0][1]?.body);
  });
  it('shows the server reason and keeps the draft when the backend refuses an unsupported construct on save', async () => {
    const reason = 'Conversations are not supported: m8flow does not execute Conversation elements.';
    const fetchMock = stubFetch();
    const defaultFetch = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (input, init) => {
      if (String(input).includes('/files/') && init?.method === 'PUT') {
        return new Response(JSON.stringify({ error_code: 'unsupported_bpmn', message: reason }), {
          status: 400,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return defaultFetch(input, init);
    });
    renderModeler(EDITOR_CONTEXT);
    const draft = await screen.findByLabelText('Canvas draft');
    const unsavedXml = '<bpmn:definitions><bpmn:collaboration><bpmn:conversation id="c1"/></bpmn:collaboration></bpmn:definitions>';
    fireEvent.change(draft, { target: { value: unsavedXml } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(reason);
    expect(screen.getByRole('alert')).not.toHaveTextContent('failed: 400');
    expect(draft).toHaveValue(unsavedXml);
  });
  it('warns on save about lane names that match no group or user, and clears the warning once fixed', async () => {
    const fetchMock = stubFetch();
    const defaultFetch = fetchMock.getMockImplementation()!;
    let laneWarnings = ['ghost'];
    fetchMock.mockImplementation(async (input, init) => {
      if (String(input).includes('/files/') && init?.method === 'PUT') {
        return jsonResponse({ lane_warnings: laneWarnings });
      }
      return defaultFetch(input, init);
    });
    renderModeler(EDITOR_CONTEXT);
    const draft = await screen.findByLabelText('Canvas draft');
    fireEvent.change(draft, { target: { value: '<bpmn:definitions>lanes</bpmn:definitions>' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(/Lane names that match no group or user: ghost\./)).toBeInTheDocument();

    laneWarnings = [];
    fireEvent.change(draft, { target: { value: '<bpmn:definitions>fixed</bpmn:definitions>' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByText(/Lane names that match no group or user/)).not.toBeInTheDocument());
  });
  afterEach(() => {
    canvasStub.onFetchConnectorProfiles = undefined;
    canvasStub.onLaunchCallActivityEditor = undefined;
    // Unmount before restoring: a late fetch would otherwise re-render the page against reset session-hook mocks.
    cleanup();
    vi.restoreAllMocks();
  });

  it('hides delete and set-as-primary on the primary BPMN and shows View XML', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'View XML' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New file' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Set as primary' })).not.toBeInTheDocument();
  });

  it('passes active timer-start schedule details to the modeler toolbar', async () => {
    stubFetch({
      ...DETAIL,
      status: 'published',
      timer_start_schedules: [{ next_run_at: '2026-11-18T16:30:00Z' }],
    });
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    expect(await screen.findByTestId('modeler-timer-schedule-status')).toHaveTextContent(
      'Timer starts: 1 active',
    );
  });

  it('opens a secondary BPMN file that owns the called process id', async () => {
    stubFetch(DETAIL, [
      {
        id: 'finance/invoice-approval',
        tenant_id: 'tenant-a',
        display_name: 'Invoice Approval',
        group_id: 'finance',
        group_display_name: 'Finance',
        bpmn_processes: [
          { id: 'Process_simple_call_child', file_name: 'simple-call-child.bpmn' },
        ],
        status: 'published',
        last_run_at: null,
        runs_30d: 0,
      },
    ]);
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Open called process' }));

    expect(await screen.findByText('called-child-file')).toBeInTheDocument();
  });

  it('shows an actionable message when Launch Editor cannot resolve the called process', async () => {
    stubFetch(DETAIL, []);
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Open called process' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not find a BPMN process');
    expect(screen.getByRole('alert')).toHaveTextContent('Publish its process model in this tenant');
  });

  it('deletes a non-primary file after confirm and returns to the overview', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT, '/processes/finance:invoice-approval/modeler/notes.md');

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByRole('heading', { name: 'Delete file' })).toBeInTheDocument();
    const deleteButtons = screen.getAllByRole('button', { name: 'Delete' });
    fireEvent.click(deleteButtons[deleteButtons.length - 1]);

    expect(await screen.findByText('overview')).toBeInTheDocument();
  });

  it('opens View XML with the current file contents', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));
    expect(await screen.findByText(FILE_XML)).toBeInTheDocument();
  });

  it('saves edited XML back to the file and re-seeds the canvas', async () => {
    const fetchMock = stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    const editor = await screen.findByRole('textbox', { name: 'XML editor' });
    const edited = '<bpmn:definitions xmlns:bpmn="http://bpmn" id="edited" />';
    fireEvent.change(editor, { target: { value: edited } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    // Dialog closes only once the PUT resolves.
    await waitFor(() => {
      expect(screen.queryByRole('textbox', { name: 'XML editor' })).not.toBeInTheDocument();
    });
    const put = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).includes('/files/invoice-approval.bpmn') &&
        (init as RequestInit | undefined)?.method === 'PUT',
    );
    expect(put).toBeDefined();
    expect(String((put?.[1] as RequestInit).body)).toContain('edited');
    // The canvas stub echoes its `xml` prop through `saveXML`, so reopening
    // proves the page handed the edited XML back down to it.
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));
    expect(await screen.findByRole('textbox', { name: 'XML editor' })).toHaveValue(edited);
  });

  it('offers save or discard when cancelling the XML editor with unsaved edits', async () => {
    const fetchMock = stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    const editor = await screen.findByRole('textbox', { name: 'XML editor' });
    const edited = '<bpmn:definitions xmlns:bpmn="http://bpmn" id="edited" />';
    fireEvent.change(editor, { target: { value: edited } });

    // Cancel does not close while dirty — it prompts instead.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('heading', { name: 'Unsaved changes' })).toBeInTheDocument();
    // Radix aria-hides the editor beneath the stacked modal, so it only
    // answers a `hidden` query — it is still mounted, holding the edits.
    expect(
      screen.getByRole('textbox', { name: 'XML editor', hidden: true }),
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input).includes('/files/') && (init as RequestInit | undefined)?.method === 'PUT',
      ),
    ).toBe(false);

    // Keep editing returns to the editor with the edits intact.
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }));
    expect(screen.queryByRole('heading', { name: 'Unsaved changes' })).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'XML editor' })).toHaveValue(edited);

    // Discard closes without writing.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(
      screen.queryByRole('textbox', { name: 'XML editor', hidden: true }),
    ).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input).includes('/files/') && (init as RequestInit | undefined)?.method === 'PUT',
      ),
    ).toBe(false);
  });

  it('saves from the unsaved-changes modal', async () => {
    const fetchMock = stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    const editor = await screen.findByRole('textbox', { name: 'XML editor' });
    const edited = '<bpmn:definitions xmlns:bpmn="http://bpmn" id="from-prompt" />';
    fireEvent.change(editor, { target: { value: edited } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Unsaved changes' })).not.toBeInTheDocument();
    });
    const put = fetchMock.mock.calls.find(
      ([input, init]) =>
        String(input).includes('/files/invoice-approval.bpmn') &&
        (init as RequestInit | undefined)?.method === 'PUT',
    );
    expect(String((put?.[1] as RequestInit).body)).toContain('from-prompt');
    expect(
      screen.queryByRole('textbox', { name: 'XML editor', hidden: true }),
    ).not.toBeInTheDocument();
  });

  it('closes the XML editor straight away when nothing was edited', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    expect(await screen.findByRole('textbox', { name: 'XML editor' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('textbox', { name: 'XML editor' })).not.toBeInTheDocument();
  });

  it('blocks saving XML that is not well-formed', async () => {
    const fetchMock = stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    const editor = await screen.findByRole('textbox', { name: 'XML editor' });
    fireEvent.change(editor, { target: { value: '<bpmn:definitions' } });

    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input).includes('/files/') && (init as RequestInit | undefined)?.method === 'PUT',
      ),
    ).toBe(false);
  });

  it('opens View XML read-only for a viewer', async () => {
    stubFetch();
    renderModeler({
      ...EDITOR_CONTEXT,
      canManageProcesses: false,
      canStartProcesses: true,
      canManageProcessModels: false,
      canCreateProcessModelFiles: false,
      canUpdateProcessModelFiles: false,
      canDeleteProcessModelFiles: false,
    });

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'View XML' }));

    expect(await screen.findByRole('textbox', { name: 'XML editor' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
  });

  it('warns before leaving when the file is dirty', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mark dirty' }));
    fireEvent.click(screen.getByRole('link', { name: 'Process Groups' }));

    expect(await screen.findByRole('heading', { name: 'Unsaved changes' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stay' }));
    expect(screen.getByText('canvas-ready')).toBeInTheDocument();
  });

  it('links the breadcrumb back to the process model', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    const modelCrumb = await screen.findByRole('link', { name: 'Invoice Approval' });
    expect(modelCrumb).toHaveAttribute('href', '/processes/finance:invoice-approval');
    expect(screen.getByRole('link', { name: 'Finance' })).toBeInTheDocument();

    fireEvent.click(modelCrumb);
    expect(await screen.findByText('overview')).toBeInTheDocument();
  });

  it('keeps an explicit tenant on the process model crumb', async () => {
    stubFetch();
    renderModeler(
      EDITOR_CONTEXT,
      '/processes/finance:invoice-approval/modeler/invoice-approval.bpmn?tenantId=t9',
    );

    expect(await screen.findByRole('link', { name: 'Invoice Approval' })).toHaveAttribute(
      'href',
      '/processes/finance:invoice-approval?tenantId=t9',
    );
  });

  it('hides mutating chrome for a viewer', async () => {
    stubFetch();
    renderModeler({
      ...EDITOR_CONTEXT,
      canManageProcesses: false,
      canStartProcesses: true,
      canManageProcessModels: false,
      canCreateProcessModelFiles: false,
      canUpdateProcessModelFiles: false,
      canDeleteProcessModelFiles: false,
    });

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New file' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument();
  });

  it('shows Delete for a file that is not yet in the known list', async () => {
    stubFetch();
    renderModeler(EDITOR_CONTEXT, '/processes/finance:invoice-approval/modeler/just-added.md');

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Delete' })).toBeInTheDocument();
  });

  it('lets an editor load active HTTP profiles for the Config tab', async () => {
    const fetchMock = stubFetch();
    renderModeler(EDITOR_CONTEXT);

    expect(await screen.findByText('canvas-ready')).toBeInTheDocument();
    expect(canvasStub.onFetchConnectorProfiles).toEqual(expect.any(Function));
    await expect(canvasStub.onFetchConnectorProfiles?.('http')).resolves.toEqual({
      profiles: [{ profile_name: 'http-prod', display_name: 'HTTP prod' }],
      hiddenFieldIds: ['basic_auth_username', 'basic_auth_password'],
      supportsProfiles: true,
    });
    const profileCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/connector-profiles'),
    );
    expect(String(profileCall?.[0])).toContain('include_inactive=false');
    expect(screen.queryByRole('link', { name: /Add profile/i })).not.toBeInTheDocument();
  });
});

/**
 * An uploaded.bpmn persists immediately, but it does not become the
 * model's primary file — so the process still starts from the old one. The
 * toolbar's "Set as primary" button was the only hint, and the "Saved" pill
 * (which only ever meant "no unsaved edits in this session") read as proof
 * the upload had taken effect.
 */
describe('ProcessModelModelerPage primary-file warning', () => {
  const UPLOADED = '/processes/finance:invoice-approval/modeler/uploaded.bpmn';
  const DETAIL_WITH_UPLOAD = {
    ...DETAIL,
    files: [
      ...DETAIL.files,
      {
        name: 'uploaded.bpmn',
        size_bytes: 500,
        updated_at: new Date(1_700_000_100 * 1000).toISOString(),
        primary: false,
      },
    ],
  };

  afterEach(() => {
    // Unmount before restoring: a late fetch would otherwise re-render the page against reset session-hook mocks.
    cleanup();
    vi.restoreAllMocks();
  });

  it('warns that a non-primary BPMN is not what the process runs', async () => {
    stubFetch(DETAIL_WITH_UPLOAD);
    renderModeler(EDITOR_CONTEXT, UPLOADED);

    const banner = await screen.findByText(/Not the primary file/i);
    expect(banner).toHaveTextContent('invoice-approval.bpmn');
  });

  it('sets the open file as primary from the warning banner', async () => {
    const fetchMock = stubFetch(DETAIL_WITH_UPLOAD);
    renderModeler(EDITOR_CONTEXT, UPLOADED);

    await screen.findByText(/Not the primary file/i);
    const banner = screen.getByText(/Not the primary file/i).closest('[role="alert"]');
    const setPrimary = Array.from(banner?.querySelectorAll('button') ?? []).find(
      (button) => button.textContent === 'Set as primary',
    );
    fireEvent.click(setPrimary as HTMLButtonElement);

    await vi.waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([, init]) => (init?.method ?? 'GET').toUpperCase() === 'PUT',
      );
      expect(put).toBeDefined();
      expect(String(put?.[1]?.body)).toContain('uploaded.bpmn');
    });
  });

  it('does not warn on the primary BPMN', async () => {
    stubFetch(DETAIL_WITH_UPLOAD);
    renderModeler(EDITOR_CONTEXT);

    await screen.findByText('canvas-ready');
    expect(screen.queryByText(/Not the primary file/i)).not.toBeInTheDocument();
  });

});

describe('ProcessModelModelerPage lifecycle', () => {
  afterEach(() => {
    // Unmount before restoring: a late fetch would otherwise re-render the page against reset session-hook mocks.
    cleanup();
    vi.restoreAllMocks();
  });

  it('shows the draft status and publishes from the header', async () => {
    const fetchMock = stubFetch({ ...DETAIL, status: 'draft' } as typeof DETAIL);
    renderModeler({ ...EDITOR_CONTEXT, canManageProcessModels: true });

    expect(await screen.findByTestId('modeler-model-status')).toHaveTextContent('Draft');
    expect(screen.queryByRole('button', { name: /Start process/ })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /^Publish$/ }));

    await waitFor(() => {
      expect(screen.getByTestId('modeler-model-status')).toHaveTextContent('Published');
    });
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ status: 'published' });
    expect(screen.getByRole('button', { name: /Start process/ })).toBeEnabled();
  });

  it('clears a publish error when the retry succeeds', async () => {
    const fetchMock = stubFetch({ ...DETAIL, status: 'draft' } as typeof DETAIL);
    const base = fetchMock.getMockImplementation()!;
    let failedOnce = false;
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method === 'PUT' && !failedOnce) {
        failedOnce = true;
        const failure = jsonResponse({ message: 'Publish blocked by validation' }, 500);
        return { ...failure, clone: () => failure };
      }
      return base(input, init);
    });
    renderModeler({ ...EDITOR_CONTEXT, canManageProcessModels: true });

    fireEvent.click(await screen.findByRole('button', { name: /^Publish$/ }));
    expect(await screen.findByText('Publish blocked by validation')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^Publish$/ }));
    await waitFor(() => {
      expect(screen.getByTestId('modeler-model-status')).toHaveTextContent('Published');
    });
    expect(screen.queryByText('Publish blocked by validation')).not.toBeInTheDocument();
  });

  it('hides Start process in the modeler for a signal-only release', async () => {
    stubFetch({ ...DETAIL, status: 'published', manual_start_available: false } as typeof DETAIL);
    renderModeler({ ...EDITOR_CONTEXT, canManageProcessModels: true });

    expect(await screen.findByTestId('modeler-model-status')).toHaveTextContent('Published');
    expect(screen.queryByRole('button', { name: 'Start process' })).not.toBeInTheDocument();
  });

  it('offers Start process and no Publish on a published model', async () => {
    stubFetch({ ...DETAIL, status: 'published' } as typeof DETAIL);
    renderModeler({ ...EDITOR_CONTEXT, canManageProcessModels: true });

    expect(await screen.findByTestId('modeler-model-status')).toHaveTextContent('Published');
    expect(await screen.findByRole('button', { name: /Start process/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Publish$/ })).not.toBeInTheDocument();
  });
});
