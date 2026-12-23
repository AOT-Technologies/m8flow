// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ProcessInstanceTaskError, ProcessInstanceTaskState } from '@/lib/processInstancesApi';
import { ProcessInstanceTaskModal } from './ProcessInstanceTaskModal';

const scriptTask: ProcessInstanceTaskState = {
  guid: 'g-script',
  bpmn_identifier: 'Script_1',
  bpmn_name: 'Compute total',
  typename: 'ScriptTask',
  state: 'COMPLETED',
  last_state_change: 101.5,
};

/** Answers the permissions-check POST for task-data, and the task GET. */
function stubFetch({
  canReadData = true,
  data = { invoice_total: 1250 } as Record<string, unknown>,
  error = null as ProcessInstanceTaskError | null,
} = {}) {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<unknown>>((url) => {
    if (String(url).includes('/permissions-check')) {
      return Promise.resolve({
        ok: true,
        json: async () => ({ results: { '/task-data/7': { GET: canReadData } } }),
      });
    }
    return Promise.resolve({ ok: true, json: async () => ({ ...scriptTask, data, error }) });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function taskCalls(fetchMock: ReturnType<typeof stubFetch>) {
  return fetchMock.mock.calls.filter(([url]) => String(url).includes('/tasks/'));
}

describe('ProcessInstanceTaskModal', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('shows task identity and its data as formatted JSON', async () => {
    const fetchMock = stubFetch();

    render(
      <MemoryRouter>
        <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={scriptTask} onClose={() => {}} />
      </MemoryRouter>,
    );

    expect(screen.getByText('Compute total (ScriptTask)')).toBeInTheDocument();
    expect(screen.getByText('g-script')).toBeInTheDocument();
    expect(await screen.findByText(/"invoice_total": 1250/)).toBeInTheDocument();
    expect(String(taskCalls(fetchMock)[0][0])).toContain('/process-instances/7/tasks/g-script?tenantId=t1');
    expect(
      screen.getByRole('link', { name: 'View process instance at the time when this task was active' }),
    ).toHaveAttribute('href', '/?to_task_guid=g-script');
  });

  it('links a call activity to its called process, and time travel keeps that view', () => {
    stubFetch();
    const callTask = { ...scriptTask, typename: 'CallActivity', called_process_identifier: 'Process_child' };

    render(
      <MemoryRouter initialEntries={['/?bpmn_process_identifier=Process_parent_call']}>
        <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={callTask} onClose={() => {}} />
      </MemoryRouter>,
    );

    expect(screen.getByRole('link', { name: 'Open called process' })).toHaveAttribute(
      'href',
      '/?bpmn_process_identifier=Process_child',
    );
    expect(
      screen.getByRole('link', { name: 'View process instance at the time when this task was active' }),
    ).toHaveAttribute('href', '/?bpmn_process_identifier=Process_parent_call&to_task_guid=g-script');
  });

  it('offers no called-process link on other tasks', () => {
    stubFetch();

    render(
      <MemoryRouter>
        <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={scriptTask} onClose={() => {}} />
      </MemoryRouter>,
    );

    expect(screen.queryByRole('link', { name: 'Open called process' })).not.toBeInTheDocument();
  });

  it('shows no task data, and does not fetch it, without the task-data permission', async () => {
    const fetchMock = stubFetch({ canReadData: false });

    render(
      <MemoryRouter>
        <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={scriptTask} onClose={() => {}} />
      </MemoryRouter>,
    );

    expect(await screen.findByText("You don't have permission to view this task's data.")).toBeInTheDocument();
    expect(screen.getByText('g-script')).toBeInTheDocument();
    expect(taskCalls(fetchMock)).toHaveLength(0);
    const [, init] = fetchMock.mock.calls.find(([url]) => String(url).includes('/permissions-check'))!;
    expect(JSON.parse(String(init?.body))).toEqual({
      requests_to_check: { '/task-data/7': ['GET'] },
    });
    // Time travel needs only instance read.
    expect(screen.getByRole('link', { name: /at the time/ })).toBeInTheDocument();
  });

  it('says no data was recorded instead of showing an empty object', async () => {
    // e.g. a start event: nothing was in scope yet.
    stubFetch({ data: {} });

    render(
      <MemoryRouter>
        <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={scriptTask} onClose={() => {}} />
      </MemoryRouter>,
    );

    expect(await screen.findByText('No data recorded for this task.')).toBeInTheDocument();
    expect(screen.queryByText('{}')).not.toBeInTheDocument();
  });

  describe('on a failed task or its catcher', () => {
    const error: ProcessInstanceTaskError = {
      code: 'HttpError404',
      message: 'The remote service answered HTTP 404.',
      time: '2026-12-23T10:00:05+00:00',
      task_id: 'Service_1',
      task_name: 'Send invoice',
    };
    const catcher = { ...scriptTask, typename: 'BoundaryEvent', error };
    const responseBody = '{"customer": "unknown"}';

    function renderModal() {
      render(
        <MemoryRouter>
          <ProcessInstanceTaskModal instanceId={7} tenantId="t1" task={catcher} onClose={() => {}} />
        </MemoryRouter>,
      );
    }

    it('shows the code, message, failed task and time, and the response body', async () => {
      stubFetch({ error: { ...error, response_body: responseBody } });
      renderModal();

      expect(screen.getByText('HttpError404')).toBeInTheDocument();
      expect(screen.getByText('The remote service answered HTTP 404.')).toBeInTheDocument();
      expect(screen.getByText('Send invoice (Service_1)')).toBeInTheDocument();
      expect(screen.getByText('2026-12-23 10:00:05')).toBeInTheDocument();
      expect(await screen.findByText(responseBody)).toBeInTheDocument();
    });

    it('leaves out the response body without the task-data permission', async () => {
      stubFetch({ canReadData: false, error: { ...error, response_body: responseBody } });
      renderModal();

      expect(await screen.findByText("You don't have permission to view this task's data.")).toBeInTheDocument();
      expect(screen.getByText('HttpError404')).toBeInTheDocument();
      expect(screen.queryByText(responseBody)).not.toBeInTheDocument();
      expect(screen.queryByText('Response')).not.toBeInTheDocument();
    });
  });

  it('offers no time-travel link for a task that has not finished', () => {
    stubFetch();

    render(
      <MemoryRouter>
        <ProcessInstanceTaskModal
          instanceId={7}
          task={{ ...scriptTask, state: 'READY' }}
          onClose={() => {}}
        />
      </MemoryRouter>,
    );

    expect(screen.queryByRole('link', { name: /at the time/ })).not.toBeInTheDocument();
  });
});
