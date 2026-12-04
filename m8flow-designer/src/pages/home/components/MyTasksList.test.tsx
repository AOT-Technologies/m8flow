// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { act, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({ fetchHomeMyTasks: vi.fn() }));

import { fetchHomeMyTasks } from '@/lib/api';
import { MyTasksList } from './MyTasksList';

const mockFetch = fetchHomeMyTasks as unknown as ReturnType<typeof vi.fn>;

describe('MyTasksList', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    mockFetch.mockReset();
  });

  // Polling is gated on tab visibility; pin it so tests don't depend on jsdom's default.
  const setVisibility = (state: DocumentVisibilityState) =>
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);

  it('surfaces a task assigned after mount without a reload', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    setVisibility('visible');
    mockFetch.mockResolvedValueOnce([]).mockResolvedValueOnce([
      {
        id: 9,
        task_title: 'Submit Request',
        task_name: 'submit',
        tenant_id: 't1',
        tenant_name: 't1',
        lane_name: 'Submitters',
        created_at: null,
        process_instance_id: 3,
      },
    ]);
    render(<MyTasksList />, { wrapper: MemoryRouter });
    expect(await screen.findByText('No pending tasks.')).toBeInTheDocument();

    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(await screen.findByText('Submit Request')).toBeInTheDocument();
  });

  it('does not poll while the tab is hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    setVisibility('hidden');
    mockFetch.mockResolvedValue([]);
    render(<MyTasksList />, { wrapper: MemoryRouter });
    expect(await screen.findByText('No pending tasks.')).toBeInTheDocument();

    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('renders title, waiting-on line, and verbose relative time', () => {
    const nowSec = Math.floor(Date.now() / 1000);
    render(
      <MyTasksList
        tasks={[
          {
            id: 1,
            task_title: 'Submit WFH Request',
            task_name: 'Submit_WFH',
            tenant_id: 'aot-demo',
            tenant_name: 'aot-demo',
            lane_name: 'aot-demo:reviewer',
            created_at: new Date((nowSec - 10 * 3600) * 1000).toISOString(),
            process_instance_id: 100,
          },
        ]}
      />,
      { wrapper: MemoryRouter },
    );

    expect(screen.getByText('My tasks')).toBeInTheDocument();
    expect(screen.getByText('View all')).toBeInTheDocument();
    expect(screen.getByText('Submit WFH Request')).toBeInTheDocument();
    expect(screen.getByText('aot-demo · waiting on aot-demo:reviewer')).toBeInTheDocument();
    expect(screen.getByText('about 10 hours ago')).toBeInTheDocument();
  });

  it('links "View all" to the inbox and each row to its task detail', () => {
    render(
      <MyTasksList
        tasks={[
          {
            id: 42,
            task_title: 'Review Expense Claim',
            task_name: 'review',
            tenant_id: 't1',
            tenant_name: 't1',
            lane_name: null,
            created_at: null,
            process_instance_id: 7,
          },
        ]}
      />,
      { wrapper: MemoryRouter },
    );
    expect(screen.getByRole('link', { name: 'View all' })).toHaveAttribute('href', '/task-review');
    expect(screen.getByRole('link', { name: /Review Expense Claim/ })).toHaveAttribute(
      'href',
      '/task-review/42',
    );
  });

  it('falls back to task_name when task_title is empty', () => {
    render(
      <MyTasksList
        tasks={[
          {
            id: 2,
            task_title: null,
            task_name: 'Approve',
            tenant_id: 't1',
            tenant_name: 't1',
            lane_name: null,
            created_at: null,
            process_instance_id: 1,
          },
        ]}
      />,
      { wrapper: MemoryRouter },
    );
    expect(screen.getByText('Approve')).toBeInTheDocument();
    expect(screen.getByText('t1 · waiting on —')).toBeInTheDocument();
  });

  it('shows empty copy when there are no tasks', () => {
    render(<MyTasksList tasks={[]} />, { wrapper: MemoryRouter });
    expect(screen.getByText('No pending tasks.')).toBeInTheDocument();
  });
});
