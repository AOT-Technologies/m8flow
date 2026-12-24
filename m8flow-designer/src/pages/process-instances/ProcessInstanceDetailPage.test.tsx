// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Outlet, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { SessionFixtureContext } from '@/components/session/testSupport';
import type { TaskRetryAvailability } from '@/lib/processInstancesApi';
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
import ProcessInstanceDetailPage from './ProcessInstanceDetailPage';

// bpmn-js's raw ESM doesn't resolve under Vitest's Node-based SSR runner.
// These tests stay on states that never mount <InstanceDiagramViewer>
// (invalid id, tenant gate, 404, fetch error, no-bpmn_xml).
function renderWithOutlet(context: SessionFixtureContext, initial = '/process-instances/7') {
  mockUseActiveTenant.mockReturnValue(activeTenantFromContext(context));
  mockUseCapabilities.mockReturnValue(capabilitiesFromContext(context));
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route element={<Outlet context={context} />}>
          <Route path="/process-instances" element={<div>process-instances-list</div>} />
          <Route path="/process-instances/:instanceId" element={<ProcessInstanceDetailPage />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

function mockDetail(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    id: 7,
    process_model_identifier: 'finance/invoice-approval',
    process_model_display_name: 'Invoice Approval',
    status: 'waiting',
    started_by: 'editor',
    started_at: new Date(1_700_000_000 * 1000).toISOString(),
    ended_at: null,
    updated_at: new Date(1_700_000_100 * 1000).toISOString(),
    last_milestone_bpmn_name: null,
    bpmn_xml: null,
    tasks: [],
    ...overrides,
  };
}

function emptyList() {
  return { results: [] };
}

function stubFetches(
  detail: Record<string, unknown> | { errorStatus: number },
  retryAvailability: TaskRetryAvailability | TaskRetryAvailability[] = {
    available: true,
    reason: null,
    attempt_limit: 3,
    attempts_used: 1,
    attempts_remaining: 2,
    attempts: [{
      attempt_number: 1,
      outcome: 'failed',
      started_at: '2026-12-01T12:00:00Z',
      finished_at: '2026-12-01T12:00:01Z',
      failure_type: 'ServiceTaskExecutionError',
      failure_message: 'Remote service timed out.',
      actor: 'andre@example.test',
    }],
  },
  retryFailure?: { status: number; body: { error_code: string; message: string } },
) {
  const availabilitySequence = Array.isArray(retryAvailability) ? retryAvailability : [retryAvailability];
  let availabilityReads = 0;
  return vi.fn().mockImplementation((url: string, init?: RequestInit) => {
    const path = String(url);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (path.includes('/retry-availability')) {
      const next = availabilitySequence[Math.min(availabilityReads++, availabilitySequence.length - 1)];
      return Promise.resolve({
        ok: true,
        json: async () => next,
      });
    }
    if (method === 'POST') {
      if (path.includes('/task-runs/') && retryFailure) {
        return Promise.resolve({
          ok: false,
          status: retryFailure.status,
          json: async () => retryFailure.body,
        });
      }
      return Promise.resolve({
        ok: true,
        json: async () => ({ id: 7, status: 'terminated' }),
      });
    }
    if (method === 'DELETE') {
      return Promise.resolve({ ok: true, json: async () => ({ id: 7, deleted: true }) });
    }
    if (path.includes('/pending-tasks')) {
      return Promise.resolve({ ok: true, json: async () => emptyList() });
    }
    if (path.includes('/completed-tasks')) {
      return Promise.resolve({
        ok: true,
        json: async () => ({ completed_by_me: [], all_completed: [] }),
      });
    }
    if (path.includes('/external-form-notifications')) {
      return Promise.resolve({
        ok: true,
        json: async () => ({ results: [], pagination: { count: 0, total: 0, pages: 0, page: 1 } }),
      });
    }
    if (path.includes('/events') || path.includes('/milestones')) {
      return Promise.resolve({ ok: true, json: async () => emptyList() });
    }
    if ('errorStatus' in detail) {
      return Promise.resolve({ ok: false, status: detail.errorStatus });
    }
    return Promise.resolve({
      ok: true,
      json: async () => detail,
    });
  });
}

const editorCtx: SessionFixtureContext = {
  scopedTenantId: 't1',
  selectedTenantId: 't1',
  isSuperAdmin: false,
  canManageProcesses: true,
};

describe('ProcessInstanceDetailPage', () => {
  afterEach(() => {
    // Unmount before restoring: a late fetch would otherwise re-render the page against reset session-hook mocks.
    cleanup();
    vi.restoreAllMocks();
  });

  it('shows "not found" for a non-numeric id without fetching', () => {
    renderWithOutlet(
      { scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false },
      '/process-instances/not-a-number',
    );
    expect(screen.getByText('Process instance not found.')).toBeInTheDocument();
  });

  it('loads the instance for an All-Tenants super-admin instead of prompting', async () => {
    const fetchMock = stubFetches(mockDetail({ tenant_id: 't2', tenant_name: 'Tenant Two' }));
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ scopedTenantId: null, selectedTenantId: null, isSuperAdmin: true });

    // Instance ids are globally unique, so no tenant is needed to resolve one.
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(
      screen.queryByText('Process instances are tenant-scoped. Select a concrete tenant in the sidebar.'),
    ).not.toBeInTheDocument();
  });

  it('shows "not found" when the backend 404s', async () => {
    vi.stubGlobal('fetch', stubFetches({ errorStatus: 404 }));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByText('Process instance not found.')).toBeInTheDocument();
    });
  });

  it('shows a visible error for a non-404 fetch failure', async () => {
    vi.stubGlobal('fetch', stubFetches({ errorStatus: 500 }));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
  });

  it('shows mockup shell: title, metadata placeholders, completable tasks, tabs; no Download', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    // The heading renders from the URL param before the fetch resolves; wait on fetched data instead.
    expect(await screen.findByText(/Invoice Approval/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Process Instance ID: 7' })).toBeInTheDocument();
    expect(screen.getByText('Started by')).toBeInTheDocument();
    expect(screen.getByText('Updated')).toBeInTheDocument();
    expect(screen.getByText('Last milestone')).toBeInTheDocument();
    expect(screen.getByText('Revision')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Open tasks' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Diagram' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Milestones' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Events' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Messages' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Tasks' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Download/ })).not.toBeInTheDocument();
    expect(
      screen.getByText(
        'No BPMN diagram is available for this instance (its process definition may have been removed).',
      ),
    ).toBeInTheDocument();
  });

  it('keeps the Diagram tab without model-file read, e.g. for a submitter', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ bpmn_xml: null })));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    expect(await screen.findByRole('tab', { name: 'Diagram' })).toHaveAttribute('data-state', 'active');
    expect(screen.getByText(/No BPMN diagram is available/)).toBeInTheDocument();
  });

  it('renders Updated and Last milestone from the GET; Revision stays an em dash', async () => {
    vi.stubGlobal(
      'fetch',
      stubFetches(
        mockDetail({
          updated_at: new Date(1_700_000_100 * 1000).toISOString(),
          last_milestone_bpmn_name: 'Approval gate',
        }),
      ),
    );

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByText('Approval gate')).toBeInTheDocument();
    });
    expect(screen.getByText('2023-11-14 22:15:00')).toBeInTheDocument();
    expect(screen.getByText('Revision').parentElement).toHaveTextContent('Revision—');
  });

  it('shows em dash when Updated and Last milestone are unset', async () => {
    vi.stubGlobal(
      'fetch',
      stubFetches(mockDetail({ updated_at: null, last_milestone_bpmn_name: '   ' })),
    );

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    // The heading renders before the detail fetch resolves; wait for the details, not just the heading.
    await waitFor(() => {
      expect(screen.getByText('Updated')).toBeInTheDocument();
    });
    expect(screen.getByRole('heading', { name: 'Process Instance ID: 7' })).toBeInTheDocument();
    expect(screen.getByText('Updated').parentElement).toHaveTextContent('Updated—');
    expect(screen.getByText('Last milestone').parentElement).toHaveTextContent('Last milestone—');
    expect(screen.getByText('Revision').parentElement).toHaveTextContent('Revision—');
  });

  it('copies the current URL from Copy link', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText }, userAgent: 'test' });
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(writeText).toHaveBeenCalledWith(window.location.href);
  });

  it('shows Messages empty copy and Tasks completed-by-me empty copy', async () => {
    // Radix's Tabs, like its DropdownMenu, doesn't switch under a plain
    // fireEvent.click in jsdom — use @testing-library/user-event, per the
    // map's Notes.
    const user = userEvent.setup();
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByRole('tab', { name: 'Messages' })).toBeInTheDocument();
    });
    await user.click(screen.getByRole('tab', { name: 'Messages' }));
    expect(screen.getByText('No messages recorded for this process instance.')).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: 'Tasks' }));
    await waitFor(() => {
      expect(
        screen.getByText('You have not completed any tasks for this process instance.'),
      ).toBeInTheDocument();
    });
  });

  it('shows the External form emails tab only with secrets read access', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail()));
    const view = renderWithOutlet({ ...editorCtx, canReadSecrets: false });
    await waitFor(() => expect(screen.getByRole('tab', { name: 'Tasks' })).toBeInTheDocument());
    expect(screen.queryByRole('tab', { name: 'External form emails' })).not.toBeInTheDocument();
    view.unmount();

    renderWithOutlet({ ...editorCtx, canReadSecrets: true });
    await waitFor(() => expect(screen.getByRole('tab', { name: 'External form emails' })).toBeInTheDocument());
  });

  it("scopes the emails tab to the instance's own tenant for a super-admin on All tenants", async () => {
    const user = userEvent.setup();
    const fetchMock = stubFetches(mockDetail({ tenant_id: 't9' }));
    vi.stubGlobal('fetch', fetchMock);
    renderWithOutlet({
      scopedTenantId: null,
      selectedTenantId: null,
      isSuperAdmin: true,
      canReadSecrets: true,
    });

    await user.click(await screen.findByRole('tab', { name: 'External form emails' }));

    await waitFor(() => {
      const emailCalls = fetchMock.mock.calls
        .map(([url]) => String(url))
        .filter((url) => url.includes('/external-form-notifications'));
      expect(emailCalls).toHaveLength(1);
      expect(emailCalls[0]).toContain('process_instance_id=7');
      expect(emailCalls[0]).toContain('tenantId=t9');
    });
  });

  it('shows terminate and suspend for an editor on a waiting instance', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Terminate' })).toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'Cancel instance' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Suspend' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument();
  });

  it('swaps resume in for suspend when the instance is suspended', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'suspended' })));

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'Terminate' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Suspend' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel instance' })).not.toBeInTheDocument();
  });

  it('hides lifecycle buttons on an instance the editor only has a task in', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ started_by_me: false, assigned_to_me: true })));

    renderWithOutlet({ ...editorCtx, canReadAllProcessInstances: false });

    await waitFor(() => {
      expect(screen.getByText(/Invoice Approval/)).toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: 'Terminate' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Suspend' })).not.toBeInTheDocument();
  });

  it('hides lifecycle buttons when the caller cannot manage processes', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet({ scopedTenantId: 't1', selectedTenantId: 't1', isSuperAdmin: false });

    await waitFor(() => {
      expect(screen.getByText(/Invoice Approval/)).toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: 'Terminate' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Suspend' })).not.toBeInTheDocument();
  });

  it('hides lifecycle buttons on a completed instance', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'complete' })));

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByText(/Invoice Approval/)).toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: 'Terminate' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel instance' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Suspend' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument();
  });

  it('offers authorized deletion for a completed instance and confirms before deleting', async () => {
    const fetchMock = stubFetches(mockDetail({ status: 'complete' }));
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({
      scopedTenantId: 't1',
      selectedTenantId: 't1',
      isSuperAdmin: false,
      canDeleteProcessInstances: true,
    });

    const deleteButton = await screen.findByRole('button', { name: 'Delete process instance' });
    expect(deleteButton).toBeInTheDocument();
    fireEvent.click(deleteButton);

    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('permanently deleted');
    expect(fetchMock).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ method: 'DELETE' }),
    );

    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/v1.0/m8flow/process-instances/7?tenantId=t1',
        expect.objectContaining({ method: 'DELETE' }),
      );
      expect(screen.getByText('process-instances-list')).toBeInTheDocument();
    });
  });

  it('does not offer process-instance deletion without the DELETE permission', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'complete' })));

    renderWithOutlet({
      scopedTenantId: 't1',
      selectedTenantId: 't1',
      isSuperAdmin: false,
      canManageProcesses: true,
      canDeleteProcessInstances: false,
    });

    await screen.findByRole('heading', { name: 'Process Instance ID: 7' });
    expect(screen.queryByRole('button', { name: 'Delete process instance' })).not.toBeInTheDocument();
  });

  it('offers and submits retry for failed compensation with permission', async () => {
    const fetchMock = stubFetches(mockDetail({ status: 'error', has_failed_compensation: true }));
    vi.stubGlobal('fetch', fetchMock);
    renderWithOutlet({ ...editorCtx, canRetryProcessInstances: true });

    fireEvent.click(await screen.findByRole('button', { name: 'Retry compensation' }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/process-instances/7/retry'),
        expect.objectContaining({ method: 'POST' }),
      );
    });
  });

  it('hides retry when the user lacks permission', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'error', has_failed_compensation: true })));
    renderWithOutlet({ ...editorCtx, canRetryProcessInstances: false });

    await screen.findByRole('heading', { name: 'Process Instance ID: 7' });
    expect(screen.queryByRole('button', { name: 'Retry compensation' })).not.toBeInTheDocument();
  });

  it('shows task retry availability and history, then retries the selected task run after confirmation', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(mockDetail({
      status: 'error',
      error_message: 'Service failed',
      tasks: [{
        guid: taskRunId,
        task_run_id: taskRunId,
        bpmn_identifier: 'Update_CRM',
        bpmn_name: 'Update CRM',
        typename: 'ServiceTask',
        state: 'ERROR',
        last_state_change: null,
      }],
    }));
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });

    expect(await screen.findByRole('heading', { name: 'Failed task: Update CRM' })).toBeInTheDocument();
    expect(await screen.findByText('1 of 3 manual retries used (2 remaining)')).toBeInTheDocument();
    expect(screen.getByText(/Attempt 1: failed at/)).toBeInTheDocument();
    expect(screen.getByText(/andre@example\.test/)).toBeInTheDocument();
    expect(screen.getByText('Remote service timed out.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry task' }));

    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('External effects from the previous attempt may happen again.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry task' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining(`/process-instances/7/task-runs/${taskRunId}/retry?tenantId=t1`),
        expect.objectContaining({ method: 'POST' }),
      );
    });
  });

  it('uses a neutral message when refresh fails after a retry leaves the instance in error', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(mockDetail({
      status: 'error',
      tasks: [{
        guid: taskRunId,
        task_run_id: taskRunId,
        bpmn_identifier: 'Update_CRM',
        bpmn_name: 'Update CRM',
        typename: 'ServiceTask',
        state: 'ERROR',
        last_state_change: null,
      }],
    }));
    const originalFetch = fetchMock.getMockImplementation();
    let retryRequestCompleted = false;
    fetchMock.mockImplementation((url: string, init?: RequestInit) => {
      const path = String(url);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (method === 'POST' && path.includes(`/task-runs/${taskRunId}/retry`)) {
        retryRequestCompleted = true;
        return Promise.resolve({ ok: true, json: async () => ({ id: 7, status: 'error' }) });
      }
      if (retryRequestCompleted && method === 'GET' && path.includes('/m8flow/process-instances/7?')) {
        return Promise.resolve({ ok: false, status: 503 });
      }
      return originalFetch!(url, init);
    });
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });

    fireEvent.click(await screen.findByRole('button', { name: 'Retry task' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry task' }));

    expect(await screen.findByText(
      'The retry request completed, but the process instance could not be refreshed. Reload the page to verify its current state.',
    )).toBeInTheDocument();
    expect(screen.queryByText('Could not retry the failed task')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry task' })).not.toBeInTheDocument();
  });

  it('does not load task retry availability for a non-error instance', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(mockDetail({
      status: 'waiting',
      tasks: [{
        guid: taskRunId,
        task_run_id: taskRunId,
        bpmn_identifier: 'Update_CRM',
        bpmn_name: 'Update CRM',
        typename: 'ServiceTask',
        state: 'ERROR',
        last_state_change: null,
      }],
    }));
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });

    await screen.findByRole('heading', { name: 'Process Instance ID: 7' });
    expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining('/retry-availability'), expect.anything());
  });

  it('does not load task retry availability without retry permission', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(mockDetail({
      status: 'error',
      tasks: [{
        guid: taskRunId,
        bpmn_identifier: 'Update_CRM',
        bpmn_name: 'Update CRM',
        typename: 'ServiceTask',
        state: 'ERROR',
        last_state_change: null,
      }],
    }));
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: false });

    await screen.findByRole('heading', { name: 'Process Instance ID: 7' });
    expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining('/retry-availability'), expect.anything());
  });

  it('shows the retry limit reason and hides the action when no attempts remain', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(
      mockDetail({
        status: 'error',
        tasks: [{
          guid: taskRunId,
          bpmn_identifier: 'Update_CRM',
          bpmn_name: 'Update CRM',
          typename: 'ScriptTask',
          state: 'ERROR',
          last_state_change: null,
        }],
      }),
      {
        available: false,
        reason: 'retry_limit_reached',
        attempt_limit: 3,
        attempts_used: 3,
        attempts_remaining: 0,
        attempts: [],
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });

    expect(await screen.findByText('The manual retry limit has been reached.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry task' })).not.toBeInTheDocument();
  });

  it('explains that manual retry is disabled when the task retry limit is zero', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(
      mockDetail({
        status: 'error',
        tasks: [{
          guid: taskRunId,
          bpmn_identifier: 'Update_CRM',
          bpmn_name: 'Update CRM',
          typename: 'ScriptTask',
          state: 'ERROR',
          last_state_change: null,
        }],
      }),
      {
        available: false,
        reason: 'retry_limit_reached',
        attempt_limit: 0,
        attempts_used: 0,
        attempts_remaining: 0,
        attempts: [],
      },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });

    expect(await screen.findByText('Manual retry is disabled for this task.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry task' })).not.toBeInTheDocument();
  });

  it('refreshes availability when a retry is rejected after the final attempt was consumed', async () => {
    const taskRunId = '5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca';
    const fetchMock = stubFetches(
      mockDetail({
        status: 'error',
        tasks: [{
          guid: taskRunId,
          task_run_id: taskRunId,
          bpmn_identifier: 'Update_CRM',
          bpmn_name: 'Update CRM',
          typename: 'ServiceTask',
          state: 'ERROR',
          last_state_change: null,
        }],
      }),
      [
        {
          available: true,
          reason: null,
          attempt_limit: 1,
          attempts_used: 0,
          attempts_remaining: 1,
          attempts: [],
        },
        {
          available: false,
          reason: 'retry_limit_reached',
          attempt_limit: 1,
          attempts_used: 1,
          attempts_remaining: 0,
          attempts: [{
            attempt_number: 1,
            outcome: 'failed',
            started_at: '2026-12-01T12:00:00Z',
            finished_at: '2026-12-01T12:00:01Z',
            failure_type: 'ServiceTaskExecutionError',
            failure_message: 'Remote service timed out.',
            actor: 'andre@example.test',
          }],
        },
      ],
      { status: 409, body: { error_code: 'retry_limit_reached', message: 'Retry limit reached.' } },
    );
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet({ ...editorCtx, canRetryFailedTaskRuns: true });
    fireEvent.click(await screen.findByRole('button', { name: 'Retry task' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry task' }));

    expect(await screen.findByText('The manual retry limit has been reached.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry task' })).not.toBeInTheDocument();
  });

  it('confirms terminate via the dialog then posts and refreshes', async () => {
    const fetchMock = stubFetches(mockDetail());
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Terminate' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Terminate' }));

    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('Terminate process instance?');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Terminate' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/process-instances/7/terminate'),
        expect.objectContaining({ method: 'POST' }),
      );
    });
  });

  it('does not post terminate when the confirmation dialog is cancelled', async () => {
    const fetchMock = stubFetches(mockDetail());
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Terminate' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Terminate' }));

    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('confirms cancel with an optional reason, then posts it', async () => {
    const fetchMock = stubFetches(mockDetail());
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx);

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel instance' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('Cancel process instance?');
    fireEvent.change(within(dialog).getByLabelText('Reason (optional)'), {
      target: { value: '  Customer withdrew  ' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel instance' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/process-instances/7/cancel'),
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ reason: 'Customer withdrew' }) }),
      );
    });
  });

  it('posts cancel without a body when no reason is given, and Keep running posts nothing', async () => {
    const fetchMock = stubFetches(mockDetail());
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx);

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel instance' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Keep running' }));
    expect(fetchMock).not.toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ method: 'POST' }));

    fireEvent.click(screen.getByRole('button', { name: 'Cancel instance' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel instance' }));
    await waitFor(() => {
      const cancelCall = fetchMock.mock.calls.find(([url]) => String(url).includes('/process-instances/7/cancel'));
      expect(cancelCall?.[1]).toEqual(expect.objectContaining({ method: 'POST' }));
      expect(cancelCall?.[1]?.body).toBeUndefined();
    });
  });

  it('refetches open tasks once cancel changes the status', async () => {
    let cancelled = false;
    const base = stubFetches(mockDetail());
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if ((init?.method ?? 'GET').toUpperCase() === 'POST') cancelled = true;
      else if (cancelled && /process-instances\/7(\?|$)/.test(String(url))) {
        return Promise.resolve({ ok: true, json: async () => mockDetail({ status: 'cancelled' }) });
      }
      return base(url, init);
    });
    vi.stubGlobal('fetch', fetchMock);
    const pendingCalls = () => fetchMock.mock.calls.filter(([url]) => String(url).includes('/pending-tasks')).length;

    renderWithOutlet(editorCtx);

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel instance' }));
    const before = pendingCalls();
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel instance' }));

    await waitFor(() => expect(screen.getByText('Cancelled')).toBeInTheDocument());
    await waitFor(() => expect(pendingCalls()).toBeGreaterThan(before));
  });

  it('shows the error status and Retry compensation after an undo step fails', async () => {
    let failed = false;
    const base = stubFetches(mockDetail());
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if ((init?.method ?? 'GET').toUpperCase() === 'POST') {
        failed = true;
        return Promise.resolve({ ok: false, status: 500, json: async () => ({}) });
      }
      if (failed && /process-instances\/7(\?|$)/.test(String(url))) {
        return Promise.resolve({
          ok: true,
          json: async () => mockDetail({ status: 'error', has_failed_compensation: true }),
        });
      }
      return base(url, init);
    }));

    renderWithOutlet({ ...editorCtx, canRetryProcessInstances: true });

    fireEvent.click(await screen.findByRole('button', { name: 'Cancel instance' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel instance' }));

    expect(await screen.findByRole('button', { name: 'Retry compensation' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel instance' })).not.toBeInTheDocument();
    expect(screen.getByText(/500/)).toBeInTheDocument();
  });

  it('hides cancel without the cancel permission', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail()));

    renderWithOutlet({ ...editorCtx, canCancelProcessInstances: false });

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Terminate' })).toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: 'Cancel instance' })).not.toBeInTheDocument();
  });

  it('posts suspend immediately without a confirmation dialog', async () => {
    const fetchMock = stubFetches(mockDetail());
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Suspend' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Suspend' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringContaining('/process-instances/7/suspend'),
        expect.objectContaining({ method: 'POST' }),
      );
    });
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  it('shows the Process Error banner with the recorded message for an errored instance', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'error', error_message: 'proxy said 502' })));

    renderWithOutlet(editorCtx);

    expect(await screen.findByText('Process Error')).toBeInTheDocument();
    expect(screen.getByText(/experienced an unexpected error and cannot continue/)).not.toHaveTextContent(
      'proxy said 502',
    );
    expect(screen.getByText('Error message:')).toBeInTheDocument();
    expect(screen.getByText('proxy said 502')).toBeInTheDocument();
  });

  it('has no Process Error banner for a healthy instance', async () => {
    vi.stubGlobal('fetch', stubFetches(mockDetail({ status: 'complete', error_message: null })));

    renderWithOutlet(editorCtx);

    await screen.findByText('Process Instance ID: 7');
    await waitFor(() => expect(screen.queryByText('Process Error')).not.toBeInTheDocument());
  });

  it('loads the instance as of a task and offers the way back', async () => {
    const fetchMock = stubFetches(
      mockDetail({
        tasks: [
          {
            guid: 'g-script',
            bpmn_identifier: 'Script_1',
            bpmn_name: 'Compute total',
            typename: 'ScriptTask',
            state: 'COMPLETED',
            last_state_change: 101.5,
          },
        ],
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx, '/process-instances/7?to_task_guid=g-script');

    expect(await screen.findByText('Compute total')).toBeInTheDocument();
    expect(screen.getByText(/Viewing process instance at the time when/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View current process instance state.' })).toHaveAttribute(
      'href',
      '/process-instances/7',
    );
    const detailCall = fetchMock.mock.calls.find(([url]) =>
      String(url).match(/\/process-instances\/7\?/),
    );
    expect(String(detailCall?.[0])).toContain('to_task_guid=g-script');
  });

  it('loads a called child process with a breadcrumb back to the instance', async () => {
    const fetchMock = stubFetches(
      mockDetail({
        called_process: { bpmn_process_identifier: 'Process_child', process_model_identifier: 'm/child' },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    renderWithOutlet(editorCtx, '/process-instances/7?bpmn_process_identifier=Process_child');

    expect(await screen.findByText('Process_child')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /#7$/ })).toHaveAttribute('href', '/process-instances/7');
    const detailCall = fetchMock.mock.calls.find(([url]) => String(url).match(/\/process-instances\/7\?/));
    expect(String(detailCall?.[0])).toContain('bpmn_process_identifier=Process_child');
  });

  it.each([400, 404])('offers the way back when the as-of-task load fails with %i', async (errorStatus) => {
    vi.stubGlobal('fetch', stubFetches({ errorStatus }));

    renderWithOutlet(editorCtx, '/process-instances/7?to_task_guid=x');

    expect(await screen.findByRole('link', { name: 'View current process instance state.' })).toHaveAttribute(
      'href',
      '/process-instances/7',
    );
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });
});
