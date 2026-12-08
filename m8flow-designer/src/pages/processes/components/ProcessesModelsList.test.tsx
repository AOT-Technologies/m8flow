// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import type { ReactElement } from 'react';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

import { ProcessesModelsList } from './ProcessesModelsList';
import { ApiError, type ProcessModelListItem } from '@/lib/api';

// The list keeps its search / status / sort in the URL.
const render = (ui: ReactElement) => rtlRender(ui, { wrapper: MemoryRouter });

const MODELS: ProcessModelListItem[] = [
  {
    id: 'finance/invoice-approval',
    tenant_id: 't1',
    display_name: 'Invoice Approval',
    group_id: 'finance',
    group_display_name: 'Finance',
    last_run_at: new Date(1_700_000_000 * 1000).toISOString(),
    runs_30d: 4,
    status: 'published',
  },
  {
    id: 'onboarding/new-hire',
    tenant_id: 't1',
    display_name: 'New Hire',
    group_id: 'onboarding',
    group_display_name: 'Onboarding',
    last_run_at: null,
    runs_30d: 0,
    status: 'draft',
  },
];

describe('ProcessesModelsList', () => {
  it.each(['unknown', 'PUBLISHED', ''])('falls back to all models for status=%s', (status) => {
    rtlRender(
      <MemoryRouter initialEntries={[`/processes?status=${status}`]}>
        <ProcessesModelsList models={MODELS} />
      </MemoryRouter>,
    );

    expect(screen.getByText('Invoice Approval')).toBeInTheDocument();
    expect(screen.getByText('New Hire')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Status:/ })).toHaveTextContent('All');
  });

  it('renders models and opens on Open click', () => {
    const onOpen = vi.fn();
    render(
      <ProcessesModelsList
        models={MODELS}
        onOpenModel={onOpen}
      />,
    );

    expect(screen.getByText('Invoice Approval')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Open' })[0]);
    expect(onOpen).toHaveBeenCalledWith(MODELS[0]);
  });

  it('drops the run-metric columns when the backend sends none', () => {
    render(
      <ProcessesModelsList
        models={MODELS.map((model) => ({ ...model, runs_30d: null, last_run_at: null }))}
      />,
    );

    expect(screen.getByText('Invoice Approval')).toBeInTheDocument();
    expect(screen.queryByText('Runs 30d')).not.toBeInTheDocument();
    expect(screen.queryByText('Last run')).not.toBeInTheDocument();
  });

  it('filters by search', () => {
    render(<ProcessesModelsList models={MODELS} />);
    fireEvent.change(screen.getByLabelText('Search process models'), {
      target: { value: 'hire' },
    });
    expect(screen.getByText('New Hire')).toBeInTheDocument();
    expect(screen.queryByText('Invoice Approval')).not.toBeInTheDocument();
  });

  it('shows group empty state and Clear filter', () => {
    const onClear = vi.fn();
    render(
      <ProcessesModelsList
        models={[]}
        groupFilter="finance"
        scopeLabel="Finance"
        totalUnfilteredCount={12}
        onClearGroupFilter={onClear}
      />,
    );
    expect(screen.getByText('No models in this group')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }));
    expect(onClear).toHaveBeenCalled();
  });

  it('no longer renders a "Browse groups" button (scope pill replaces it)', () => {
    render(<ProcessesModelsList models={MODELS} />);
    expect(screen.queryByRole('button', { name: 'Browse groups' })).not.toBeInTheDocument();
  });

  it('opens create when New process model is enabled', () => {
    const onCreate = vi.fn();
    render(<ProcessesModelsList models={MODELS} onCreateModel={onCreate} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'New process model' })[0]);
    expect(onCreate).toHaveBeenCalled();
  });

  it('hides New process model when create is not offered', () => {
    render(<ProcessesModelsList models={MODELS} />);
    expect(screen.queryByRole('button', { name: 'New process model' })).not.toBeInTheDocument();
  });

  it('opens the overflow menu and confirms delete', async () => {
    // Radix's DropdownMenu (ActionMenu) doesn't open under a plain
    // fireEvent.click in jsdom — use @testing-library/user-event, per the
    // map's Notes.
    const user = userEvent.setup();
    const onDelete = vi.fn().mockResolvedValue(undefined);
    render(<ProcessesModelsList models={MODELS} onDeleteModel={onDelete} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    await user.click(await screen.findByRole('menuitem', { name: 'Delete' }));

    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Delete process model?')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(onDelete).toHaveBeenCalledWith(MODELS[0]));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
  });

  it('surfaces the has-instances (409) reason in the delete dialog', async () => {
    const user = userEvent.setup();
    const onDelete = vi.fn().mockRejectedValue(new ApiError('/x', 409, 'DELETE'));
    render(<ProcessesModelsList models={MODELS} onDeleteModel={onDelete} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    await user.click(await screen.findByRole('menuitem', { name: 'Delete' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    expect(await within(dialog).findByText(/still has process instances/i)).toBeInTheDocument();
    // Dialog stays open so the user can read the reason.
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  });

  it('does not offer Delete when onDeleteModel is not provided', async () => {
    const user = userEvent.setup();
    render(<ProcessesModelsList models={MODELS} />);
    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    expect(await screen.findByRole('menuitem', { name: 'Open' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Delete' })).not.toBeInTheDocument();
  });

  // --- Publish lifecycle -------------------------------------

  it('renders the real status for each model instead of a blank cell', () => {
    render(<ProcessesModelsList models={MODELS} />);

    expect(screen.getByText('Published')).toBeInTheDocument();
    expect(screen.getByText('Draft')).toBeInTheDocument();
  });

  it('filters by status', async () => {
    const user = userEvent.setup();
    render(<ProcessesModelsList models={MODELS} />);

    // Counts live in the menu, never in the trigger.
    await user.click(screen.getByRole('button', { name: 'Status: All' }));
    expect(await screen.findByRole('menuitemradio', { name: /^All \d+$/ })).toHaveAttribute('aria-checked', 'true');
    await user.click(screen.getByRole('menuitemradio', { name: /Draft/ }));
    expect(screen.getByRole('button', { name: 'Status: Draft' })).toBeInTheDocument();

    expect(screen.getByText('New Hire')).toBeInTheDocument();
    expect(screen.queryByText('Invoice Approval')).not.toBeInTheDocument();
  });

  it('opens the owner filter and renders available owners', async () => {
    const user = userEvent.setup();
    render(
      <ProcessesModelsList
        models={MODELS}
        owners={[{ id: 11, username: 'editor' }, { id: 12, username: 'admin' }]}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Owner: All' }));

    expect(await screen.findByRole('menuitemradio', { name: 'All' })).toBeInTheDocument();
    expect(screen.getByRole('menuitemradio', { name: 'editor' })).toBeInTheDocument();
    expect(screen.getByRole('menuitemradio', { name: 'admin' })).toBeInTheDocument();
  });

  it('only offers Start on published models', () => {
    render(<ProcessesModelsList models={MODELS} onStartModel={vi.fn()} />);

    // MODELS has one published + one draft model, so exactly one Start
    // button should render — draft/paused models can't be started.
    expect(screen.getAllByRole('button', { name: 'Start' })).toHaveLength(1);
  });

  it('offers Pause and Unpublish on a published model', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi.fn();
    render(<ProcessesModelsList models={MODELS} onChangeModelStatus={onChangeStatus} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    expect(await screen.findByRole('menuitem', { name: 'Pause' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Unpublish' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Publish' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('menuitem', { name: 'Pause' }));
    await waitFor(() => expect(onChangeStatus).toHaveBeenCalledWith(MODELS[0], 'paused'));
  });

  it('offers Publish but not Pause on a draft model', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi.fn();
    render(<ProcessesModelsList models={MODELS} onChangeModelStatus={onChangeStatus} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[1]);
    expect(await screen.findByRole('menuitem', { name: 'Publish' })).toBeInTheDocument();
    // draft -> paused is refused by the backend, so it is not offered here.
    expect(screen.queryByRole('menuitem', { name: 'Pause' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('menuitem', { name: 'Publish' }));
    await waitFor(() => expect(onChangeStatus).toHaveBeenCalledWith(MODELS[1], 'published'));
  });

  it('hides lifecycle actions from users who cannot manage processes', async () => {
    const user = userEvent.setup();
    render(<ProcessesModelsList models={MODELS} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    await screen.findByRole('menuitem', { name: 'Open' });
    expect(screen.queryByRole('menuitem', { name: 'Pause' })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Unpublish' })).not.toBeInTheDocument();
  });

  it('surfaces the reason when a status change is refused', async () => {
    const user = userEvent.setup();
    const onChangeStatus = vi
      .fn()
      .mockRejectedValue(new ApiError('/p', 400, 'PUT', 'Cannot change status from draft to paused'));
    render(<ProcessesModelsList models={MODELS} onChangeModelStatus={onChangeStatus} />);

    await user.click(screen.getAllByRole('button', { name: 'More actions' })[0]);
    await user.click(await screen.findByRole('menuitem', { name: 'Pause' }));

    expect(await screen.findByText(/Cannot change status from draft to paused/)).toBeInTheDocument();
  });

  it('treats a model with no status as published, matching the backend default', () => {
    // Version skew: a backend without publish lifecycle support sends no `status`. Defaulting
    // to draft here would mark every legacy model Draft and strip its Start
    // button while the backend starts it happily (the OpenAPI contract documents
    // absent => published).
    const legacy = [{ ...MODELS[0], status: undefined as unknown as 'published' }];
    render(<ProcessesModelsList models={legacy} onStartModel={vi.fn()} />);

    expect(screen.getByText('Published')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Start' })).toHaveLength(1);
  });

  describe('pagination', () => {
    const many = Array.from({ length: 30 }, (_, i) => ({ ...MODELS[0], id: `finance/model-${i}`, display_name: `Model ${i}` }));
    const rowCount = (container: HTMLElement) => container.querySelectorAll('[data-slot="data-table-row"]').length;

    it('shows exactly 25 rows per page by default and the rest on the next page', () => {
      const { container } = render(<ProcessesModelsList models={many} />);
      expect(rowCount(container)).toBe(25);
      expect(screen.getByText('1–25 of 30')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
      expect(rowCount(container)).toBe(5);
      expect(screen.getByText('26–30 of 30')).toBeInTheDocument();
    });

    it('honours the rows-per-page choice in the URL', () => {
      const { container } = rtlRender(
        <MemoryRouter initialEntries={['/processes?perPage=50']}>
          <ProcessesModelsList models={many} />
        </MemoryRouter>,
      );
      expect(rowCount(container)).toBe(30);
    });
  });
});
