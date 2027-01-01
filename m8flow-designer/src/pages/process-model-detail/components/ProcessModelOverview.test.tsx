// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError, type ProcessModelDetail } from '@/lib/api';
import {
  fileKind,
  formatBytes,
  formatDuration,
  ProcessModelOverview,
} from './ProcessModelOverview';

const DETAIL: ProcessModelDetail = {
  id: 'finance/invoice-approval',
  tenant_id: 't1',
  display_name: 'Invoice Approval',
  description: 'Two-step',
  group_id: 'finance',
  group_display_name: 'Finance',
  last_run_at: new Date(1_700_000_000 * 1000).toISOString(),
  running_now: 1,
  status: 'published',
  runs_30d: 12,
  recent_instances: [
    {
      id: 1042,
      started_by: 'editor',
      started_at: new Date(1_700_000_000 * 1000).toISOString(),
      duration_seconds: 102,
      status: 'complete',
    },
  ],
  timer_start_schedules: [],
  files: [
    {
      name: 'invoice-approval.bpmn',
      size_bytes: 24576,
      updated_at: new Date(1_700_000_000 * 1000).toISOString(),
      primary: true,
    },
    {
      name: 'invoice-form-schema.json',
      size_bytes: 3000,
      updated_at: new Date(1_700_000_000 * 1000).toISOString(),
      primary: false,
    },
  ],
};

function renderOverview(detail: ProcessModelDetail = DETAIL) {
  return render(
    <MemoryRouter>
      <ProcessModelOverview canReadFiles detail={detail} />
    </MemoryRouter>,
  );
}

function LocationProbe() {
  return <output data-testid="location">{useLocation().pathname}</output>;
}

describe('formatDuration / formatBytes / fileKind', () => {
  it('formats duration and bytes', () => {
    expect(formatDuration(null)).toBe('—');
    expect(formatDuration(12)).toBe('12s');
    expect(formatDuration(102)).toBe('1m 42s');
    expect(formatBytes(500)).toBe('500 B');
    expect(formatBytes(24576)).toBe('24 KB');
  });

  it('maps file extensions', () => {
    expect(fileKind('a.bpmn')).toEqual({ ext: 'BPMN', label: 'BPMN' });
    expect(fileKind('test_notes.json')).toEqual({ ext: 'JSON', label: 'BPMN test' });
    expect(fileKind('form-schema.json')).toEqual({ ext: 'JSON', label: 'Form schema' });
    expect(fileKind('form-uischema.json')).toEqual({ ext: 'JSON', label: 'UI schema' });
    expect(fileKind('notes.md')).toEqual({ ext: 'MD', label: 'Markdown' });
  });
});

describe('ProcessModelOverview', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('submitter view: no files, identifier, or run metrics; only their own instances', () => {
    render(
      <MemoryRouter>
        <ProcessModelOverview
          detail={{ ...DETAIL, files: [], last_run_at: null, running_now: null, runs_30d: null }}
          onStart={vi.fn()}
        />
      </MemoryRouter>,
    );

    expect(screen.getByRole('heading', { name: 'Invoice Approval' })).toBeInTheDocument();
    expect(screen.getByText('Two-step')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start process' })).toBeInTheDocument();
    expect(screen.getByText('1042')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View all' })).toBeInTheDocument();
    expect(screen.queryByTestId('process-model-stats')).not.toBeInTheDocument();
    expect(screen.queryByText('Identifier')).not.toBeInTheDocument();
    expect(screen.queryByText('finance/invoice-approval')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Files' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument();
  });

  it('lists the primary BPMN first regardless of API order', () => {
    const at = DETAIL.files[0].updated_at;
    renderOverview({
      ...DETAIL,
      files: [
        { name: 'a-schema.json', size_bytes: 10, updated_at: at, primary: false },
        { name: 'b.md', size_bytes: 10, updated_at: at, primary: false },
        { name: 'z-main.bpmn', size_bytes: 10, updated_at: at, primary: true },
      ],
    });

    expect(screen.getAllByText(/\.(bpmn|json|md)$/).map((el) => el.textContent)).toEqual([
      'z-main.bpmn',
      'a-schema.json',
      'b.md',
    ]);
  });

  it('renders live identity, stats, instances, and files', () => {
    renderOverview();

    expect(screen.getByRole('heading', { name: 'Invoice Approval' })).toBeInTheDocument();
    expect(screen.getByText('Two-step')).toBeInTheDocument();
    expect(screen.getByText('finance/invoice-approval')).toBeInTheDocument();
    expect(screen.getByText('Running now')).toBeInTheDocument();
    expect(screen.getByText('Runs 30d')).toBeInTheDocument();
    expect(screen.getByText('View all 12')).toBeInTheDocument();
    expect(screen.getByText('1042')).toBeInTheDocument();
    expect(screen.getByText('editor')).toBeInTheDocument();
    expect(screen.getByText('invoice-approval.bpmn')).toBeInTheDocument();
    expect(screen.getByText('Primary')).toBeInTheDocument();
    const groupLinks = screen.getAllByRole('link', { name: /Finance/ });
    expect(groupLinks).toHaveLength(3);
    for (const link of groupLinks) {
      expect(link).toHaveAttribute('href', '/processes?group=finance');
    }
    const breadcrumbs = within(screen.getByRole('navigation', { name: 'Breadcrumb' }));
    expect(breadcrumbs.getByRole('link', { name: 'Process Groups' })).toHaveAttribute('href', '/processes');
    expect(breadcrumbs.getByRole('link', { name: 'Finance' })).toHaveAttribute('href', '/processes?group=finance');
    expect(breadcrumbs.getByText(DETAIL.display_name)).toHaveAttribute('aria-current', 'page');
  });

  it('shows active timer-start schedule times for a published model', () => {
    const nextRun = '2026-11-18T16:30:00Z';
    renderOverview({
      ...DETAIL,
      timer_start_schedules: [{ next_run_at: nextRun }, { next_run_at: '2026-11-18T17:00:00Z' }],
    });

    expect(screen.getByRole('heading', { name: 'Timer start schedules' })).toBeInTheDocument();
    expect(screen.getByText('2 active schedules')).toBeInTheDocument();
    expect(screen.getByText('Next run 1:')).toBeInTheDocument();
    expect(screen.getByText('Next run 2:')).toBeInTheDocument();
    expect(document.querySelector(`time[datetime="${nextRun}"]`)).toBeInTheDocument();
  });

  it('does not describe schedules as active for a draft model', () => {
    renderOverview({
      ...DETAIL,
      status: 'draft',
      timer_start_schedules: [{ next_run_at: '2026-11-18T16:30:00Z' }],
    });

    expect(screen.getByText('There are no active timer start schedules for this model.')).toBeInTheDocument();
    expect(screen.queryByText('1 active schedule')).not.toBeInTheDocument();
  });

  it('navigates back to the process list from the breadcrumb', async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={['/processes/finance:invoice-approval']}>
        <Routes>
          <Route
            path="/processes/:processModelId"
            element={
              <>
                <ProcessModelOverview canReadFiles detail={DETAIL} />
                <LocationProbe />
              </>
            }
          />
          <Route path="/processes" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );

    await user.click(screen.getByRole('link', { name: 'Process Groups' }));
    expect(screen.getByTestId('location')).toHaveTextContent('/processes');
  });

  it('omits unpublished facts and shows placeholder stats', () => {
    renderOverview();

    // 'Published' is no longer in this list: it is now a real lifecycle
    // status pill, not one of the invented facts from the mockup.
    expect(screen.queryByText('Owner')).not.toBeInTheDocument();
    expect(screen.queryByText('Trigger')).not.toBeInTheDocument();
    expect(screen.queryByText('Success rate')).not.toBeInTheDocument();
    expect(screen.getByText('Median time')).toBeInTheDocument();
    expect(screen.getByText('Errors 30d')).toBeInTheDocument();
    expect(screen.getAllByText('—')).toHaveLength(2);
  });

  it('keeps header and file-creation controls from navigating', () => {
    renderOverview();

    expect(screen.queryByRole('button', { name: 'Start process' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Open in modeler/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save as template' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Copy' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit identity' })).not.toBeInTheDocument();
    // No permitted header actions means no kebab at all, not an empty menu.
    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add file' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Run BPMN tests' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Create script unit test' })).not.toBeInTheDocument();
  });

  it('starts a process when onStart is provided', async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} onStart={onStart} />
      </MemoryRouter>,
    );
    const start = screen.getByRole('button', { name: 'Start process' });
    expect(start).not.toBeDisabled();
    fireEvent.click(start);
    await waitFor(() => {
      expect(onStart).toHaveBeenCalledTimes(1);
    });
  });

  it('shows the shared unstartable message when start fails with 422', async () => {
    const { ApiError } = await import('@/lib/api');
    const onStart = vi.fn().mockRejectedValue(new ApiError('/start', 422, 'POST'));
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} onStart={onStart} />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Start process' }));
    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toMatch(/missing a start event/);
    });
  });

  it('packs supported files and creates a draft when onSaveAsTemplate is provided', async () => {
    const user = userEvent.setup();
    const onSaveAsTemplate = vi.fn();
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (String(url).includes('/v1.0/m8flow/templates') && init?.method === 'POST') {
          return Promise.resolve({
            ok: true,
            json: async () => ({ id: 7 }),
          });
        }
        return Promise.resolve({
          ok: true,
          text: async () => '<bpmn/>',
        });
      }),
    );
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} onSaveAsTemplate={onSaveAsTemplate} />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    const saveAs = await screen.findByRole('menuitem', { name: 'Save as template' });
    expect(saveAs).not.toBeDisabled();
    await user.click(saveAs);
    fireEvent.click(screen.getByRole('button', { name: 'Create template' }));
    await waitFor(() => {
      expect(onSaveAsTemplate).toHaveBeenCalledWith(7);
    });
    const fileGets = vi
      .mocked(fetch)
      .mock.calls.filter(([url, init]) => String(url).includes('/files/') && (!init || !init.method || init.method === 'GET'));
    expect(fileGets.map(([url]) => String(url))).toEqual(
      expect.arrayContaining([
        expect.stringContaining('/process-models/finance:invoice-approval/files/invoice-approval.bpmn'),
        expect.stringContaining('/process-models/finance:invoice-approval/files/invoice-form-schema.json'),
      ]),
    );
    expect(fileGets).toHaveLength(2);
  });

  it('opens copy when onCopy is provided', async () => {
    const user = userEvent.setup();
    const onCopy = vi.fn().mockResolvedValue({ id: 'finance/invoice-approval-copy' });
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} canManage onCopy={onCopy} />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    const copy = await screen.findByRole('menuitem', { name: 'Copy' });
    expect(copy).not.toBeDisabled();
    await user.click(copy);
    fireEvent.click(screen.getByRole('button', { name: 'Copy process model' }));
    await waitFor(() => {
      expect(onCopy).toHaveBeenCalledWith({
        id: 'invoice-approval-copy',
        display_name: 'Invoice Approval (copy)',
      });
    });
  });

  it('runs BPMN tests when a test_*.json file is present', async () => {
    const onRunBpmnTests = vi.fn().mockResolvedValue({
      all_passed: true,
      passing: [{ passed: true, bpmn_file: 'invoice-approval.bpmn', test_case_identifier: 'happy_path' }],
      failing: [],
    });
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{
            ...DETAIL,
            files: [
              ...DETAIL.files,
              {
                name: 'test_invoice-approval.json',
                size_bytes: 40,
                updated_at: new Date(1_700_000_000 * 1000).toISOString(),
                primary: false,
              },
            ],
          }}
          canManage
          onRunBpmnTests={onRunBpmnTests}
        />
      </MemoryRouter>,
    );
    const run = screen.getByRole('button', { name: 'Run BPMN tests' });
    expect(run).not.toBeDisabled();
    fireEvent.click(run);
    await waitFor(() => {
      expect(onRunBpmnTests).toHaveBeenCalled();
    });
    expect(screen.getByText('All 1 test passed.')).toBeInTheDocument();
  });

  it('lets an editor add, set primary, and delete files', async () => {
    const onAdd = vi.fn().mockResolvedValue(undefined);
    const onDelete = vi.fn().mockResolvedValue(undefined);
    const onSetPrimary = vi.fn().mockResolvedValue(undefined);
    const files = [
      ...DETAIL.files,
      {
        name: 'extra.bpmn',
        size_bytes: 100,
        updated_at: new Date(1_700_000_000 * 1000).toISOString(),
        primary: false,
      },
    ];
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, files }}
          canManage
          onAddFile={onAdd}
          onDeleteFile={onDelete}
          onSetPrimary={onSetPrimary}
        />
      </MemoryRouter>,
    );
    const addFile = screen.getByRole('button', { name: 'Add file' });
    expect(addFile).not.toBeDisabled();
    fireEvent.click(addFile);
    expect(screen.getByRole('heading', { name: 'Add file' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByTitle('Set as primary'));
    await waitFor(() => {
      expect(onSetPrimary).toHaveBeenCalledWith('extra.bpmn');
    });
    fireEvent.click(screen.getAllByTitle('Delete file')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => {
      expect(onDelete).toHaveBeenCalledWith('invoice-form-schema.json');
    });
  });

  it('lets an editor edit display name and description', async () => {
    const user = userEvent.setup();
    const onUpdate = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} canManage onUpdateIdentity={onUpdate} />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Edit identity' }));
    fireEvent.change(screen.getByLabelText('Process model display name'), {
      target: { value: 'Invoices' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => {
      expect(onUpdate).toHaveBeenCalledWith({
        display_name: 'Invoices',
        description: 'Two-step',
      });
    });
  });

  it('wires the recent-instances "View all" link and each row id to Process Instances (capstone)', () => {
    renderOverview();

    expect(screen.getByRole('link', { name: /View all/ })).toHaveAttribute(
      'href',
      '/process-instances?search=Invoice%20Approval',
    );
    expect(screen.getByRole('link', { name: '1042' })).toHaveAttribute(
      'href',
      '/process-instances/1042',
    );
  });

  it('wires each file row to its own modeler link and download', () => {
    renderOverview();

    const viewLinks = screen.getAllByTitle('View file');
    expect(viewLinks).toHaveLength(DETAIL.files.length);
    expect(viewLinks[0]).toHaveAttribute(
      'href',
      '/processes/finance:invoice-approval/modeler/invoice-approval.bpmn',
    );
    expect(viewLinks[1]).toHaveAttribute(
      'href',
      '/processes/finance:invoice-approval/modeler/invoice-form-schema.json',
    );

    const downloadButtons = screen.getAllByTitle('Download file');
    expect(downloadButtons).toHaveLength(DETAIL.files.length);
    for (const button of downloadButtons) {
      expect(button).not.toBeDisabled();
    }
  });

  it('opens the modeler from the file name itself, not only the icon', () => {
    renderOverview();

    // the name is the obvious target, so it carries the same
    // destination as the row's icon. The icon stays for explicitness.
    const nameLink = screen.getByRole('link', { name: 'invoice-approval.bpmn' });
    expect(nameLink).toHaveAttribute(
      'href',
      '/processes/finance:invoice-approval/modeler/invoice-approval.bpmn',
    );
    expect(screen.getAllByTitle('Download file')).toHaveLength(DETAIL.files.length);
  });

  it('hides modeler access when catalog management is not granted', () => {
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={DETAIL} />
      </MemoryRouter>,
    );

    expect(screen.queryByText('Open in modeler')).not.toBeInTheDocument();
    expect(screen.queryByTitle('Edit file')).not.toBeInTheDocument();
    expect(screen.getAllByTitle('View file')).toHaveLength(DETAIL.files.length);
    expect(screen.queryByRole('button', { name: 'Add file' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Tests' })).not.toBeInTheDocument();
  });

  it('shows empty copy when there are no instances or files', () => {
    renderOverview({
      ...DETAIL,
      recent_instances: [],
      files: [],
    });

    expect(screen.getByText('No instances yet.')).toBeInTheDocument();
    expect(screen.getByText('No files yet.')).toBeInTheDocument();
    expect(screen.getByText('Files (0)')).toBeInTheDocument();
  });

  it('does not offer modeler access when there is no primary file', () => {
    renderOverview({ ...DETAIL, files: [{ ...DETAIL.files[1], primary: false }] });

    expect(screen.queryByRole('button', { name: /Open in modeler/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Open in modeler/ })).not.toBeInTheDocument();
  });

  // --- Publish lifecycle -------------------------------------

  it('hides Start and explains the status when the model is a draft', () => {
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={{ ...DETAIL, status: 'draft' }} onStart={vi.fn()} />
      </MemoryRouter>,
    );

    // workflow.start refuses drafts with a 409, so Start is not offered at all.
    expect(screen.queryByRole('button', { name: /Start process/ })).not.toBeInTheDocument();
    const status = screen.getByTestId('process-model-status');
    expect(status).toHaveTextContent('Draft');
    expect(status).toHaveTextContent(/Publish it to start instances/);
  });

  it('shows Start as the primary action and Edit in modeler once published', () => {
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, status: 'published' }}
          canManage
          onStart={vi.fn()}
          onChangeStatus={vi.fn()}
        />
      </MemoryRouter>,
    );

    expect(screen.getByTestId('process-model-status')).toHaveTextContent('Published');
    expect(screen.getByRole('button', { name: /Start process/ })).toBeEnabled();
    expect(screen.getByRole('link', { name: /Edit in modeler/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Publish$/ })).not.toBeInTheDocument();
  });

  it('offers Resume as the primary action on a paused model', async () => {
    const onChangeStatus = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, status: 'paused' }}
          canManage
          onStart={vi.fn()}
          onChangeStatus={onChangeStatus}
        />
      </MemoryRouter>,
    );

    expect(screen.queryByRole('button', { name: /Start process/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Resume/ }));
    await waitFor(() => expect(onChangeStatus).toHaveBeenCalledWith('published'));
  });

  it('enables Start once the model is published', () => {
    render(
      <MemoryRouter>
        <ProcessModelOverview canReadFiles detail={{ ...DETAIL, status: 'published' }} onStart={vi.fn()} />
      </MemoryRouter>,
    );

    expect(screen.getByRole('button', { name: 'Start process' })).toBeEnabled();
  });

  it('shows the model status pill', () => {
    renderOverview({ ...DETAIL, status: 'paused' });
    expect(screen.getByText('Paused')).toBeInTheDocument();
  });

  it('offers Publish as the primary action on a draft model', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, status: 'draft' }}
          canManage
          onChangeStatus={onChangeStatus}
        />
      </MemoryRouter>,
    );

    // Publish is no longer hidden in the overflow menu, and draft -> paused
    // is refused by the backend, so a draft has no overflow actions at all.
    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^Publish$/ }));
    await waitFor(() => expect(onChangeStatus).toHaveBeenCalledWith('published'));
  });

  it('offers Publish on an unchanged published model when a library decision has a newer version', () => {
    const show = (library_update_available: boolean) => (
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles onPublish={vi.fn()}
          detail={{ ...DETAIL, published_version: 1, working_revision: 'r', has_unpublished_changes: false, library_update_available }}
        />
      </MemoryRouter>
    );
    const { rerender } = render(show(false));
    expect(screen.queryByText('Library update available')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /publish/i })).not.toBeInTheDocument();

    rerender(show(true));
    expect(screen.getByText('Library update available')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Publish/ })).toBeInTheDocument();
  });

  it('offers Pause and Unpublish from the header menu on a published model', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi.fn().mockResolvedValue(undefined);
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, status: 'published' }}
          canManage
          onChangeStatus={onChangeStatus}
        />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole('button', { name: 'More actions' }));
    expect(await screen.findByRole('menuitem', { name: 'Pause' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Unpublish' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Publish' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('menuitem', { name: 'Pause' }));
    await waitFor(() => expect(onChangeStatus).toHaveBeenCalledWith('paused'));
  });

  it('hides lifecycle actions from users who cannot manage the catalog', () => {
    renderOverview({ ...DETAIL, status: 'draft' });

    expect(screen.queryByRole('button', { name: 'More actions' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Publish$/ })).not.toBeInTheDocument();
  });

  it('surfaces the reason when a status change is refused', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi
      .fn()
      .mockRejectedValue(new ApiError('/p', 400, 'PUT', 'Cannot change status from draft to paused'));
    render(
      <MemoryRouter>
        <ProcessModelOverview
          canReadFiles
          detail={{ ...DETAIL, status: 'draft' }}
          canManage
          onChangeStatus={onChangeStatus}
        />
      </MemoryRouter>,
    );

    await user.click(screen.getByRole('button', { name: /^Publish$/ }));

    expect(await screen.findByText(/Cannot change status from draft to paused/)).toBeInTheDocument();
  });
});
