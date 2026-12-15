// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import { RecentInstancesTable } from './RecentInstancesTable';

describe('RecentInstancesTable', () => {
  it('renders provided rows with status pills and relative started times', () => {
    const nowSec = Math.floor(Date.now() / 1000);
    render(
      <MemoryRouter>
        <RecentInstancesTable
          rows={[
            {
              id: 721,
              tenant_id: 't1',
              tenant_name: 'aot-demo',
              process_model_display_name: 'Single Approval test',
              started_at: new Date((nowSec - 2 * 3600) * 1000).toISOString(),
              status: 'complete',
            },
            {
              id: 720,
              tenant_id: 't1',
              tenant_name: 'aot-demo',
              process_model_display_name: 'Invoice payment',
              started_at: new Date((nowSec - 3 * 3600) * 1000).toISOString(),
              status: 'error',
            },
          ]}
        />
      </MemoryRouter>,
    );

    expect(screen.getByText('Recent process instances')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'View all' })).toHaveAttribute(
      'href',
      '/process-instances',
    );
    expect(screen.getByText('721')).toBeInTheDocument();
    expect(screen.getByText('Single Approval test')).toBeInTheDocument();
    expect(screen.getByText('Complete')).toBeInTheDocument();
    expect(screen.getByText('Error')).toBeInTheDocument();
    expect(screen.getByText('2h ago')).toBeInTheDocument();
    // The row is the only control: no link nested inside the row button.
    expect(screen.getAllByRole('link')).toHaveLength(1);
  });

  it('shows empty copy when there are no rows', () => {
    render(
      <MemoryRouter>
        <RecentInstancesTable rows={[]} />
      </MemoryRouter>,
    );
    expect(screen.getByText('No recent process instances.')).toBeInTheDocument();
  });

  it('makes each row a focusable button that opens the instance on click, Enter or Space', () => {
    const row = {
      id: 721,
      tenant_id: 't1',
      tenant_name: 'aot-demo',
      process_model_display_name: 'Single Approval test',
      started_at: new Date().toISOString(),
      status: 'complete',
    };
    const renderAt = () =>
      render(
        <MemoryRouter initialEntries={['/']}>
          <Routes>
            <Route path="/" element={<RecentInstancesTable rows={[row]} />} />
            <Route path="/process-instances/:id" element={<div>instance page</div>} />
          </Routes>
        </MemoryRouter>,
      );

    const { unmount } = renderAt();
    const rowButton = screen.getByRole('button', { name: /Single Approval test/ });
    expect(rowButton).toHaveAttribute('tabindex', '0');
    expect(within(rowButton).queryByRole('link')).toBeNull();
    fireEvent.click(rowButton);
    expect(screen.getByText('instance page')).toBeInTheDocument();
    unmount();

    // Keyboard is the only path now that the row has no nested link: Enter and Space both open it.
    for (const key of ['Enter', ' ']) {
      const view = renderAt();
      fireEvent.keyDown(screen.getByRole('button', { name: /Single Approval test/ }), { key });
      expect(screen.getByText('instance page')).toBeInTheDocument();
      view.unmount();
    }
  });
});
