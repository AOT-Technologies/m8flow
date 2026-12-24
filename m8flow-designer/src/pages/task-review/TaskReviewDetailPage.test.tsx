// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const permissions = vi.hoisted(() => ({ canSubmitTaskReviews: true, canReadTaskReview: true }));
const session = vi.hoisted(() => ({ superAdmin: false }));
vi.mock('@/components/session/hooks', () => ({
  useCapabilities: () => permissions,
  useActiveTenant: () => ({ isSuperAdmin: session.superAdmin }),
}));

vi.mock('@/lib/tasksApi', () => ({
  fetchTaskReviewDetail: vi.fn(),
  changeTaskAssignment: vi.fn(),
  fetchAssigneeChoices: vi.fn(async () => ({
    groups: [{ id: '/Finance', name: 'Finance' }],
    group: '/Finance',
    users: [{ username: 'ravi', subject: 'ravi-sub', name: 'Ravi Kumar' }],
  })),
  checkTaskAssignmentActions: vi.fn(async () =>
    new Set(permissions.canSubmitTaskReviews ? ['submit-claimed'] : [])),
}));

import { ApiError, NetworkError } from '@/lib/api';
import { formatDateTime } from '@/lib/relativeTime';
import {
  changeTaskAssignment, checkTaskAssignmentActions, fetchAssigneeChoices, fetchTaskReviewDetail, type TaskReviewDetail,
} from '@/lib/tasksApi';
import TaskReviewDetailPage from './TaskReviewDetailPage';

const mockFetch = fetchTaskReviewDetail as unknown as ReturnType<typeof vi.fn>;
const mockSubmit = vi.mocked(changeTaskAssignment);

const NOW = Math.floor(Date.now() / 1000);

function mockDetail(overrides: Partial<TaskReviewDetail> = {}): TaskReviewDetail {
  return {
    task: {
      id: 42,
      task_title: 'Work From Home Request',
      task_name: 'wfh_request',
      task_type: 'User Task',
      status: 'READY',
      completed: false,
      process_model_display_name: 'HR / WFH',
      bpmn_process_identifier: 'hr/wfh',
      submitted_by: 'Priya Nair',
      created_at: new Date((NOW - 3600) * 1000).toISOString(),
    },
    form: {
      schema: {
        type: 'object',
        required: ['wfh_date', 'reason'],
        properties: {
          wfh_date: { type: 'string', format: 'date', title: 'WFH Date' },
          wfh_type: {
            type: 'string',
            title: 'WFH Type',
            enum: ['Full Day', 'Half Day (Morning)'],
            default: 'Full Day',
          },
          reason: { type: 'string', title: 'Reason for WFH', minLength: 10 },
          additional_notes: { type: 'string', title: 'Additional Notes' },
        },
      },
      ui_schema: null,
      values: {},
    },
    outcomes: [
      { value: 'approve', label: 'Approve' },
      { value: 'reject', label: 'Reject' },
    ],
    approval_chain: [
      {
        name: 'Priya Nair',
        status: 'COMPLETED',
        completed: true,
        is_current: false,
        lane_name: 'Submitter',
        completed_at: new Date((NOW - 3600) * 1000).toISOString(),
      },
      {
        name: 'You',
        status: 'READY',
        completed: false,
        is_current: true,
        lane_name: 'Manager',
        completed_at: null,
      },
    ],
    activity: [
      {
        event_type: 'process_instance_created',
        actor_name: 'Priya Nair',
        occurred_at: new Date((NOW - 3600) * 1000).toISOString(),
        task_guid: null,
        task_title: null,
      },
      {
        event_type: 'human_task_ready',
        actor_name: null,
        occurred_at: new Date((NOW - 1800) * 1000).toISOString(),
        task_guid: 'abc',
        task_title: 'Work From Home Request',
      },
    ],
    instance: {
      id: 210,
      status: 'user_input_required',
      started_at: new Date((NOW - 3600) * 1000).toISOString(),
      last_milestone_bpmn_name: 'Manager Review',
      detail_path: '/process-instances/210',
    },
    ...overrides,
  };
}

function renderDetail(initial = '/task-review/42') {
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route path="/task-review/:taskId" element={<TaskReviewDetailPage />} />
        <Route path="/task-review" element={<div>INBOX MARKER</div>} />
        <Route path="/process-instances/:instanceId" element={<div>INSTANCE MARKER</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  session.superAdmin = false;
});

describe('TaskReviewDetailPage', () => {
  it('retries a failed task load in place', async () => {
    mockFetch.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(mockDetail());
    renderDetail();
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to connect.');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('heading', { name: 'Work From Home Request' })).toBeInTheDocument();
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('requires a successful claim before enabling the form', async () => {
    const ready = mockDetail();
    mockFetch.mockResolvedValueOnce(ready).mockResolvedValueOnce({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to_me: true, claimed_at: '2026-12-01T09:00:00Z' },
    });
    vi.mocked(checkTaskAssignmentActions)
      .mockResolvedValueOnce(new Set(['claim']))
      .mockResolvedValueOnce(new Set(['unclaim', 'submit-claimed']));
    mockSubmit.mockResolvedValueOnce({});
    renderDetail();
    expect(await screen.findByRole('button', { name: 'Claim' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Claim' }));
    expect(await screen.findByText('With me')).toBeInTheDocument();
    expect(screen.getByText(/^Since /)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Release' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /Assign…|Reassign…/ })).not.toBeInTheDocument();
    expect(mockSubmit).toHaveBeenCalledWith(42, 'claim', {}, undefined);
  });

  it('assigns an unclaimed task from the dialog without claiming it first', async () => {
    const ready = mockDetail();
    mockFetch.mockResolvedValueOnce(ready).mockResolvedValueOnce({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to: 'Ravi Kumar', claimed_at: '2026-12-01T09:00:00Z' },
    });
    vi.mocked(checkTaskAssignmentActions).mockResolvedValueOnce(new Set(['claim', 'reassign']));
    mockSubmit.mockResolvedValueOnce({});
    renderDetail();
    expect(await screen.findByText('In the group queue')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Assign…' }));
    expect(await screen.findByRole('heading', { name: 'Assign task' })).toBeInTheDocument();
    // Single group: no group picker.
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    const submit = screen.getByRole('button', { name: 'Assign' });
    expect(submit).toBeDisabled();
    fireEvent.click(await screen.findByRole('radio', { name: /Ravi Kumar/ }));
    fireEvent.change(screen.getByLabelText('Optional comment'), { target: { value: 'Please cover' } });
    fireEvent.click(submit);
    await waitFor(() => expect(mockSubmit).toHaveBeenCalledWith(42, 'reassign', {
      group: '/Finance', username: 'ravi', subject: 'ravi-sub', comment: 'Please cover',
    }, undefined));
    expect(await screen.findByText('With Ravi Kumar')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Assign task' })).not.toBeInTheDocument();
  });

  it('hides assignment actions the backend does not allow', async () => {
    mockFetch.mockResolvedValueOnce(mockDetail());
    vi.mocked(checkTaskAssignmentActions).mockResolvedValueOnce(new Set(['claim']));
    renderDetail();
    expect(await screen.findByRole('button', { name: 'Claim' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Assign…|Reassign…/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Take over' })).not.toBeInTheDocument();
  });

  it('preserves entered values after a failed submit and retries only when the user submits again', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    mockSubmit.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce({ process_instance_id: 210 });
    renderDetail();
    await screen.findByRole('heading', { name: 'Work From Home Request' });
    const reason = screen.getByLabelText(/Reason for WFH/i);
    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-01' } });
    fireEvent.change(reason, { target: { value: 'Deep focus work needed at home.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to connect.');
    expect(reason).toHaveValue('Deep focus work needed at home.');
    window.dispatchEvent(new Event('online'));
    expect(mockSubmit).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(await screen.findByText('INBOX MARKER')).toBeInTheDocument();
    expect(mockSubmit).toHaveBeenCalledTimes(2);
    expect(mockSubmit.mock.calls[1]).toEqual(mockSubmit.mock.calls[0]);
  });
  it('renders editable inputs from the schema (date, enum select, textarea, applied default)', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    renderDetail();

    expect(
      await screen.findByRole('heading', { name: 'Work From Home Request' }),
    ).toBeInTheDocument();
    expect(screen.getByText('HR / WFH')).toBeInTheDocument();

    // date input
    const date = screen.getByLabelText(/WFH Date/i);
    expect(date).toHaveAttribute('type', 'date');

    // enum → ui/select, with its default applied
    const select = screen.getByRole('combobox', { name: /WFH Type/i });
    expect(select).toHaveTextContent('Full Day');
    await userEvent.setup().click(select);
    expect(await screen.findByRole('option', { name: 'Half Day (Morning)' })).toBeInTheDocument();

    // "reason" key → textarea (multiline heuristic)
    const reason = screen.getByLabelText(/Reason for WFH/i);
    expect(reason.tagName).toBe('TEXTAREA');

    // old hardcoded comment box is gone
    expect(screen.queryByPlaceholderText(/Add an optional note/)).not.toBeInTheDocument();
  });

  it('links the full instance only when the backend sends a detail path', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    const { unmount } = renderDetail();
    expect(await screen.findByRole('link', { name: /View full instance/ })).toHaveAttribute(
      'href',
      '/process-instances/210',
    );
    unmount();

    const base = mockDetail();
    mockFetch.mockResolvedValue(mockDetail({ instance: { ...base.instance, detail_path: null } }));
    renderDetail();
    expect(await screen.findByRole('heading', { name: 'Work From Home Request' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /View full instance/ })).not.toBeInTheDocument();
  });

  it('submits the entered form values + outcome, then navigates to the inbox', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    mockSubmit.mockResolvedValue({ process_instance_id: 210, status: 'complete' });
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });

    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-01' } });
    fireEvent.change(screen.getByLabelText(/Reason for WFH/i), {
      target: { value: 'Deep focus work needed at home.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    await waitFor(() =>
      expect(mockSubmit).toHaveBeenCalledWith(42, 'submit-claimed', {
        wfh_type: 'Full Day',
        wfh_date: '2026-09-01',
        reason: 'Deep focus work needed at home.',
        outcome: 'approve',
      }, undefined),
    );
    expect(await screen.findByText('INBOX MARKER')).toBeInTheDocument();
  });

  it('returns a caller without the inbox (editor) to the instance after submit', async () => {
    permissions.canReadTaskReview = false;
    try {
      const base = mockDetail();
      mockFetch.mockResolvedValue(
        mockDetail({ form: { schema: { type: 'object', properties: {} }, ui_schema: null, values: {} }, outcomes: [] }),
      );
      mockSubmit.mockResolvedValue({ process_instance_id: base.instance.id, status: 'complete' });
      renderDetail();

      await screen.findByRole('heading', { name: 'Work From Home Request' });
      expect(screen.queryByRole('link', { name: 'Task Review' })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }));

      expect(await screen.findByText('INSTANCE MARKER')).toBeInTheDocument();
    } finally {
      permissions.canReadTaskReview = true;
    }
  });

  it('shows manual task instructions and continues with an empty body', async () => {
    const base = mockDetail();
    mockFetch.mockResolvedValue(
      mockDetail({
        task: { ...base.task, task_type: 'ManualTask' },
        form: { schema: { type: 'object', properties: {} }, ui_schema: null, values: { prior: 'data' } },
        instructions: 'Sign the paper form\nand hand it to HR.',
        outcomes: [],
      }),
    );
    mockSubmit.mockResolvedValue({ process_instance_id: 210, status: 'complete' });
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    expect(screen.getByText(/Sign the paper form/)).toBeInTheDocument();
    expect(screen.queryByText('No form fields to display.')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Submit' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(mockSubmit).toHaveBeenCalledWith(42, 'submit-claimed', {}, undefined));
    expect(await screen.findByText('INBOX MARKER')).toBeInTheDocument();
  });

  it('renders and submits the form for a form-backed NoneTask', async () => {
    const base = mockDetail();
    mockFetch.mockResolvedValue(mockDetail({ task: { ...base.task, task_type: 'NoneTask' }, outcomes: [] }));
    mockSubmit.mockResolvedValue({ process_instance_id: 210, status: 'complete' });
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-01' } });
    fireEvent.change(screen.getByLabelText(/Reason for WFH/i), {
      target: { value: 'Deep focus work needed at home.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));

    await waitFor(() =>
      expect(mockSubmit).toHaveBeenCalledWith(42, 'submit-claimed', {
        wfh_type: 'Full Day',
        wfh_date: '2026-09-01',
        reason: 'Deep focus work needed at home.',
      }, undefined),
    );
  });

  it('keeps Submit for a form-less user task', async () => {
    mockFetch.mockResolvedValue(
      mockDetail({ form: { schema: { type: 'object', properties: {} }, ui_schema: null, values: {} }, outcomes: [] }),
    );
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    expect(screen.getByRole('button', { name: 'Submit' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();
  });

  it('disables submit when the process instance is suspended', async () => {
    mockFetch.mockResolvedValue(mockDetail({ instance: { ...mockDetail().instance, status: 'suspended' } }));
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    expect(
      screen.getByText('This process instance is suspended. Resume it before submitting.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(mockSubmit).not.toHaveBeenCalled();
  });

  it('renders read-only when the caller cannot work tasks (super-admin monitor view)', async () => {
    permissions.canSubmitTaskReviews = false;
    try {
      mockFetch.mockResolvedValue(mockDetail());
      renderDetail();

      await screen.findByRole('heading', { name: 'Work From Home Request' });
      expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Reject' })).toBeDisabled();
      fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
      expect(mockSubmit).not.toHaveBeenCalled();
    } finally {
      permissions.canSubmitTaskReviews = true;
    }
  });

  it('blocks submit and shows an error when a required field is empty', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });

    // leave required wfh_date + reason empty
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    expect(await screen.findByText(/Reason for WFH is required/i)).toBeInTheDocument();
    expect(mockSubmit).not.toHaveBeenCalled();
  });

  it('renders a single Submit for a linear task and submits values without an outcome', async () => {
    mockFetch.mockResolvedValue(mockDetail({ outcomes: [] }));
    mockSubmit.mockResolvedValue({ process_instance_id: 210, status: 'complete' });
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });

    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-02' } });
    fireEvent.change(screen.getByLabelText(/Reason for WFH/i), {
      target: { value: 'Home internet install visit.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));

    await waitFor(() =>
      expect(mockSubmit).toHaveBeenCalledWith(42, 'submit-claimed', {
        wfh_type: 'Full Day',
        wfh_date: '2026-09-02',
        reason: 'Home internet install visit.',
      }, undefined),
    );
  });

  it('shows that an automatic step failed after submission and prevents resubmitting', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    mockSubmit.mockRejectedValue(
      new ApiError(
        '/v1.0/m8flow/task-review/42/submit',
        500,
        'POST',
        'Task submission succeeded, but a following automatic step failed.',
        'automatic_step_failed',
        {
          taskSubmitted: true,
          automaticStepErrorMessage: 'Fail Script: script step exploded',
          processInstanceId: 210,
        },
      ),
    );
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-01' } });
    fireEvent.change(screen.getByLabelText(/Reason for WFH/i), {
      target: { value: 'Deep focus work needed at home.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    const failureAlert = await screen.findByRole('alert');
    expect(failureAlert).toHaveTextContent('The task was submitted, but the next automatic step failed.');
    expect(failureAlert).toHaveTextContent('Error message: Fail Script: script step exploded');
    expect(failureAlert).toHaveTextContent('Process instance 210 is now in Error.');
    expect(screen.getByText('Error', { selector: '[data-slot="pill"]' })).toHaveAttribute('data-tone', 'error');
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
    expect(screen.getByLabelText(/WFH Date/i)).toBeDisabled();
  });

  it('shows structured automatic-step failure when process instance id is unavailable', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    mockSubmit.mockRejectedValue(
      new ApiError(
        '/v1.0/m8flow/task-review/42/submit',
        500,
        'POST',
        'Automatic step failed.',
        'automatic_step_failed',
        { taskSubmitted: true, automaticStepErrorMessage: 'Script task failed.' },
      ),
    );
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });
    fireEvent.change(screen.getByLabelText(/WFH Date/i), { target: { value: '2026-09-01' } });
    fireEvent.change(screen.getByLabelText(/Reason for WFH/i), {
      target: { value: 'Deep focus work needed at home.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

    const failureAlert = await screen.findByRole('alert');
    expect(failureAlert).toHaveTextContent('The task was submitted, but the next automatic step failed.');
    expect(failureAlert).toHaveTextContent('Error message: Script task failed.');
    expect(failureAlert).not.toHaveTextContent('Process instance');
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  });

  it('explains the locked form until the task is claimed', async () => {
    mockFetch.mockResolvedValueOnce(mockDetail());
    vi.mocked(checkTaskAssignmentActions).mockResolvedValueOnce(new Set(['claim']));
    renderDetail();
    expect(await screen.findByText('Claim this task to fill in and submit the form.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  });

  it('names the assignee in the status badge for the viewer', async () => {
    const ready = mockDetail();
    const claimedAt = '2026-12-23T10:05:00Z';
    mockFetch.mockResolvedValueOnce({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to_me: true, claimed_at: claimedAt },
    });
    const view = renderDetail();
    expect(await screen.findByText('Assigned to you')).toBeInTheDocument();
    expect(screen.getByText(`Since ${formatDateTime(claimedAt)}`)).toBeInTheDocument();
    view.unmount();

    mockFetch.mockResolvedValueOnce({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to: 'Asha Rao', claimed_at: claimedAt },
    });
    renderDetail();
    expect(await screen.findByText('In review · Asha Rao')).toBeInTheDocument();
    expect(screen.queryByText('Assigned to you')).not.toBeInTheDocument();
  });

  it('confirms Release and warns about unsaved form changes', async () => {
    const ready = mockDetail();
    mockFetch.mockResolvedValue({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to_me: true, claimed_at: '2026-12-01T09:00:00Z' },
    });
    vi.mocked(checkTaskAssignmentActions).mockResolvedValue(new Set(['unclaim', 'submit-claimed']));
    mockSubmit.mockResolvedValueOnce({});
    renderDetail();
    fireEvent.change(await screen.findByLabelText(/Reason for WFH/), { target: { value: 'Plumber visit at home' } });
    fireEvent.click(screen.getByRole('button', { name: 'Release' }));
    expect(await screen.findByRole('heading', { name: 'Release this task?' })).toBeInTheDocument();
    expect(screen.getByText('Unsaved changes to the form will be lost.')).toBeInTheDocument();
    expect(mockSubmit).not.toHaveBeenCalled();
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Release' }));
    await waitFor(() => expect(mockSubmit).toHaveBeenCalledWith(42, 'unclaim', {}, undefined));
  });

  it('lets an admin return, take over or reassign another user\'s claim after confirming', async () => {
    const ready = mockDetail();
    mockFetch.mockResolvedValue({
      ...ready,
      task: { ...ready.task, status: 'CLAIMED', assigned_to: 'Asha Rao', claimed_at: '2026-12-01T09:00:00Z' },
    });
    vi.mocked(checkTaskAssignmentActions).mockResolvedValue(new Set(['unclaim', 'take-over', 'reassign']));
    mockSubmit.mockResolvedValue({});
    renderDetail();

    fireEvent.click(await screen.findByRole('button', { name: 'Take over' }));
    expect(await screen.findByText(/moves from Asha Rao to you/)).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }));
    expect(mockSubmit).not.toHaveBeenCalled();

    fireEvent.click(await screen.findByRole('button', { name: 'Return to queue' }));
    expect(await screen.findByRole('heading', { name: 'Return this task to the queue?' })).toBeInTheDocument();
    expect(screen.queryByText('Unsaved changes to the form will be lost.')).not.toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Return to queue' }));
    await waitFor(() => expect(mockSubmit).toHaveBeenCalledWith(42, 'unclaim', {}, undefined));

    vi.mocked(fetchAssigneeChoices).mockResolvedValueOnce({
      groups: [{ id: '/Finance', name: 'Finance' }],
      group: '/Finance',
      users: [
        { username: 'asha', subject: 'asha-sub', name: 'Asha Rao', current: true },
        { username: 'ravi', subject: 'ravi-sub', name: 'Ravi Kumar' },
      ],
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Reassign…' }));
    expect(await screen.findByRole('heading', { name: 'Reassign task' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reassign' })).toBeInTheDocument();
    expect(await screen.findByRole('radio', { name: /Asha Rao.*Current/ })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Ravi Kumar/ })).not.toHaveAccessibleName(/Current/);
  });

  it('scopes a super-admin\'s permission check and actions to the task tenant', async () => {
    session.superAdmin = true;
    const ready = mockDetail();
    mockFetch.mockResolvedValue({
      ...ready,
      task: {
        ...ready.task, tenant_id: 't2', status: 'CLAIMED', assigned_to: 'Asha Rao',
        claimed_at: '2026-12-01T09:00:00Z',
      },
    });
    vi.mocked(checkTaskAssignmentActions).mockResolvedValue(new Set(['take-over', 'reassign']));
    mockSubmit.mockResolvedValue({});
    renderDetail();

    fireEvent.click(await screen.findByRole('button', { name: 'Take over' }));
    expect(checkTaskAssignmentActions).toHaveBeenCalledWith(42, 't2');
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Take over' }));
    await waitFor(() => expect(mockSubmit).toHaveBeenCalledWith(42, 'take-over', {}, 't2'));

    fireEvent.click(await screen.findByRole('button', { name: 'Reassign…' }));
    await waitFor(() => expect(fetchAssigneeChoices).toHaveBeenCalledWith(42, '', '', 't2'));
  });

  it('shows an open unassigned approval step as Unassigned, not System', async () => {
    const ready = mockDetail();
    mockFetch.mockResolvedValue({
      ...ready,
      activity: [],
      approval_chain: [{ ...ready.approval_chain[1], name: null }],
    });
    renderDetail();
    expect(await screen.findByText('Unassigned')).toBeInTheDocument();
    expect(screen.queryByText('System')).not.toBeInTheDocument();
  });

  it('renders the approval chain and activity log', async () => {
    mockFetch.mockResolvedValue(mockDetail());
    renderDetail();

    await screen.findByRole('heading', { name: 'Work From Home Request' });

    expect(screen.getByText('Approval chain')).toBeInTheDocument();
    expect(screen.getByText('You')).toBeInTheDocument();
    expect(screen.getAllByText(/Manager/).length).toBeGreaterThan(0);

    expect(screen.getByText('Activity')).toBeInTheDocument();
    expect(screen.getByText('started the process')).toBeInTheDocument();
    expect(screen.getByText('became ready for review')).toBeInTheDocument();
    expect(screen.getByText('System')).toBeInTheDocument();
  });

  it('shows a loading state before data resolves', () => {
    mockFetch.mockReturnValue(new Promise(() => {}));
    renderDetail();
    expect(screen.getByText('Loading task…')).toBeInTheDocument();
  });

  it('shows an error state when the fetch fails', async () => {
    mockFetch.mockRejectedValue(new Error('boom'));
    renderDetail();
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
    expect(screen.getByText('boom')).toBeInTheDocument();
  });

  it('shows "not found" for a non-numeric id without fetching', () => {
    renderDetail('/task-review/not-a-number');
    expect(screen.getByText('Task not found.')).toBeInTheDocument();
    expect(mockFetch).not.toHaveBeenCalled();
  });
});
