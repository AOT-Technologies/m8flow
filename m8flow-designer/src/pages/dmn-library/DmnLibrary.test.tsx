// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { forwardRef, useImperativeHandle } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const session = vi.hoisted(() => ({ tenant: {} as Record<string, unknown>, canManageDmnLibrary: true }));
const api = vi.hoisted(() => ({
  fetchDmnLibrary: vi.fn(), fetchDmn: vi.fn(), fetchDmnVersion: vi.fn(), createDmn: vi.fn(), updateDmn: vi.fn(),
  publishDmn: vi.fn(), restoreDmn: vi.fn(), deleteDmn: vi.fn(),
}));

vi.mock('@/components/session/hooks', () => ({
  useActiveTenant: () => session.tenant,
  useCapabilities: () => ({ canReadDmnLibrary: true, canManageDmnLibrary: session.canManageDmnLibrary }),
  useTenantRegistry: () => ({ tenants: [{ id: 't1', name: 'Tenant one' }] }),
}));
vi.mock('@/lib/dmnLibraryApi', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/lib/dmnLibraryApi')>(), ...api,
}));
// The canvas itself is covered by DmnCanvas.test.tsx; "Edit" stands for a change in it.
vi.mock('@/pages/process-model-modeler/components/DiagramCanvas', () => ({
  DiagramCanvas: forwardRef(function Canvas(
    { xml, readOnly, onDirtyChange }: { xml: string; readOnly: boolean; onDirtyChange: (dirty: boolean) => void }, ref,
  ) {
    useImperativeHandle(ref, () => ({
      saveXML: async () => ({ xml: '<edited/>', baseline: 1 }),
      markSaved: () => false,
    }));
    return (
      <div data-testid="canvas" data-readonly={readOnly}>
        {xml}<button type="button" onClick={() => onDirtyChange(true)}>Edit</button>
      </div>
    );
  }),
}));

import { ApiError } from '@/lib/api';
import DmnLibraryEntryPage from './DmnLibraryEntryPage';
import DmnLibraryPage from './DmnLibraryPage';

const item = {
  key: 'discounts', tenant_id: 't1', display_name: 'Discounts', description: 'Shared', latest_version: 2,
  published_decisions: [{ id: 'discount', name: 'Discount' }], has_unpublished_changes: false,
  working_revision: 'r1', updated_at: '2026-12-01T00:00:00Z',
};
const detail = {
  ...item, dmn_xml: '<draft/>', used_by: [] as unknown[],
  versions: [2, 1].map((version) => ({ version, published_at: null, published_by: 'editor' })),
};

function show(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/dmn-library" element={<DmnLibraryPage />} />
        <Route path="/dmn-library/:dmnKey" element={<DmnLibraryEntryPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

const button = (name: string | RegExp) => screen.getByRole('button', { name });

beforeEach(() => {
  vi.clearAllMocks();
  session.tenant = { scopedTenantId: null, isSuperAdmin: false, needsTenantForWrite: false };
  session.canManageDmnLibrary = true;
  api.fetchDmnLibrary.mockResolvedValue([item]);
  api.fetchDmn.mockResolvedValue(detail);
});

describe('DMN library list', () => {
  it('creates a DMN and opens it', async () => {
    api.createDmn.mockResolvedValue({ ...detail, key: 'fees' });
    show('/dmn-library');
    expect(await screen.findByRole('link', { name: 'Open Discounts' })).toHaveAttribute('href', '/dmn-library/discounts');

    fireEvent.click(button('New DMN'));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: ' Fees ' } });
    fireEvent.change(screen.getByLabelText('Key'), { target: { value: 'fees' } });
    fireEvent.click(button('Create'));

    await waitFor(() => expect(api.createDmn).toHaveBeenCalledWith(
      { key: 'fees', display_name: 'Fees', description: '' }, null,
    ));
    await waitFor(() => expect(api.fetchDmn).toHaveBeenCalledWith('fees', null));
  });

  it('starts from a chosen .dmn file, which can be removed, and refuses other types', async () => {
    api.createDmn.mockResolvedValue({ ...detail, key: 'fees' });
    const choose = (name: string) => fireEvent.change(screen.getByLabelText('Start from a DMN file (optional)'), {
      target: { files: [Object.assign(new File(['<dmn/>'], name), { text: async () => '<dmn/>' })] },
    });
    show('/dmn-library');
    fireEvent.click(await screen.findByRole('button', { name: 'New DMN' }));
    choose('notes.txt');
    expect(screen.getByRole('alert')).toHaveTextContent('This is not a .dmn file.');
    expect(screen.queryByText('notes.txt')).toBeNull();
    choose('fees.dmn');
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.click(button('Remove'));
    expect(screen.queryByText('fees.dmn')).toBeNull();

    choose('fees.dmn');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Fees' } });
    fireEvent.change(screen.getByLabelText('Key'), { target: { value: 'fees' } });
    expect(screen.getByText('fees.dmn')).toBeInTheDocument();
    fireEvent.click(button('Create'));
    await waitFor(() => expect(api.createDmn).toHaveBeenCalledWith(
      { key: 'fees', display_name: 'Fees', description: '', dmn_xml: '<dmn/>' }, null,
    ));
  });

  it("names the tenant and links to its DMN in the All tenants view, without New DMN", async () => {
    session.tenant = { scopedTenantId: null, isSuperAdmin: true, needsTenantForWrite: true };
    show('/dmn-library');
    expect(await screen.findByText('Tenant: Tenant one')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Discounts' })).toHaveAttribute('href', '/dmn-library/discounts?tenantId=t1');
    expect(screen.queryByRole('button', { name: 'New DMN' })).toBeNull();
  });
});

describe('DMN library cards', () => {
  it('opens the DMN, in its own tenant, from anywhere on the card', async () => {
    session.tenant = { scopedTenantId: null, isSuperAdmin: true, needsTenantForWrite: true };
    show('/dmn-library');
    fireEvent.click(await screen.findByText('Shared'));
    await waitFor(() => expect(api.fetchDmn).toHaveBeenCalledWith('discounts', 't1'));
  });

  it('leaves a click that opens the link in a new tab to the browser', async () => {
    show('/dmn-library');
    fireEvent.click(await screen.findByRole('link', { name: 'Open Discounts' }), { metaKey: true });
    expect(screen.getByRole('heading', { name: 'DMN library' })).toBeInTheDocument();
    expect(api.fetchDmn).not.toHaveBeenCalled();
  });

  it('filters by search and status, and sorts by update time', async () => {
    const more = { ...item, key: 'fees', display_name: 'Fees', description: '', published_decisions: [],
      latest_version: null, updated_at: '2026-12-02T00:00:00Z' };
    api.fetchDmnLibrary.mockResolvedValue([item, more]);
    show('/dmn-library');
    const names = () => screen.queryAllByRole('heading', { level: 2 }).map((heading) => heading.textContent);
    await screen.findByText('2 DMNs');
    expect(names()).toEqual(['Fees', 'Discounts']);
    fireEvent.click(button(/Sort by last updated/));
    expect(names()).toEqual(['Discounts', 'Fees']);

    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nothing' } });
    expect(names()).toEqual([]);
    fireEvent.click(button('Clear filters'));
    const user = userEvent.setup();
    await user.click(button(/^Status/));
    await user.click(await screen.findByRole('menuitemradio', { name: 'Not published' }));
    expect(names()).toEqual(['Fees']);
  });

  it('deletes after a confirmation and keeps the card when the server refuses', async () => {
    api.deleteDmn.mockRejectedValueOnce(new ApiError('', 409, 'DELETE', 'Used by Orders.', 'dmn_in_use')).mockResolvedValueOnce({ ok: true });
    show('/dmn-library');
    for (const settled of [
      async () => { expect(await screen.findByText('Used by Orders.')).toBeInTheDocument(); expect(screen.getByText('Shared')).toBeInTheDocument(); },
      async () => { await waitFor(() => expect(screen.queryByText('Shared')).toBeNull()); },
    ]) {
      fireEvent.click(await screen.findByRole('button', { name: 'Delete Discounts' }));
      fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete' }));
      await settled();
    }
    expect(api.deleteDmn).toHaveBeenCalledWith('discounts', null);
  });

  it('offers no delete without the manage permission', async () => {
    session.canManageDmnLibrary = false;
    show('/dmn-library');
    expect(await screen.findByRole('button', { name: 'Download Discounts' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Delete Discounts' })).toBeNull();
  });
});

describe('DMN library editor', () => {
  it('saves before it publishes, with the newest revision', async () => {
    const saved = { ...detail, dmn_xml: '<edited/>', has_unpublished_changes: true, working_revision: 'r2' };
    api.updateDmn.mockResolvedValue(saved);
    api.publishDmn.mockResolvedValue({ ...saved, latest_version: 3, has_unpublished_changes: false });
    show('/dmn-library/discounts');
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    fireEvent.click(button(/^Save/));
    await waitFor(() => expect(api.updateDmn).toHaveBeenCalledWith(detail, { dmn_xml: '<edited/>' }, null));

    fireEvent.click(await screen.findByRole('button', { name: 'Publish' }));
    expect(await screen.findByText(/^Version 3 published/)).toBeInTheDocument();
    expect(api.publishDmn).toHaveBeenCalledWith(saved, null);
    expect(screen.queryByRole('button', { name: 'Publish' })).toBeNull();
  });

  it('opens an old version read-only and restores it to the draft', async () => {
    api.fetchDmnVersion.mockResolvedValue({ version: 1, dmn_xml: '<one/>' });
    api.restoreDmn.mockResolvedValue({ ...detail, dmn_xml: '<restored/>', has_unpublished_changes: true });
    show('/dmn-library/discounts');
    await screen.findByText('<draft/>');
    fireEvent.click(button('Version History'));
    fireEvent.click(screen.getAllByRole('button', { name: 'View' })[1]);
    expect(await screen.findByText('<one/>')).toHaveAttribute('data-readonly', 'true');

    fireEvent.click(button('Version History'));
    fireEvent.click(screen.getAllByRole('button', { name: 'Restore to Draft' })[1]);
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Restore to Draft' }));
    expect(await screen.findByText('<restored/>')).toHaveAttribute('data-readonly', 'false');
    expect(api.restoreDmn).toHaveBeenCalledWith(detail, 1, null);
  });

  it('lists the models in use instead of deleting', async () => {
    api.fetchDmn.mockResolvedValue({ ...detail, used_by: [
      { process_model_id: 'orders/price', display_name: 'Price order', draft_versions: ['latest'], published_versions: [1] },
    ] });
    api.updateDmn.mockResolvedValue({ ...detail, used_by: undefined }); // as the server answers a write
    show('/dmn-library/discounts');
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    fireEvent.click(button(/^Save/));
    await waitFor(() => expect(api.updateDmn).toHaveBeenCalled());
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(screen.getByRole('link', { name: 'Price order' })).toHaveAttribute('href', '/processes/orders:price');
    expect(screen.getByText('Draft: Latest · Published: 1')).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(api.deleteDmn).not.toHaveBeenCalled();
  });

  it("shows the server's reason when a change is refused", async () => {
    api.deleteDmn.mockRejectedValue(new ApiError('', 409, 'DELETE', 'These process models use it: A', 'dmn_in_use'));
    show('/dmn-library/discounts');
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('These process models use it: A')).toBeInTheDocument();
  });

  it('is read-only without the manage permission', async () => {
    session.canManageDmnLibrary = false;
    api.fetchDmn.mockResolvedValue({ ...detail, has_unpublished_changes: true });
    show('/dmn-library/discounts');
    expect(await screen.findByTestId('canvas')).toHaveAttribute('data-readonly', 'true');
    for (const name of ['Delete', 'Publish', 'Details']) expect(screen.queryByRole('button', { name })).toBeNull();
    fireEvent.click(button('Version History'));
    expect(screen.queryByRole('button', { name: 'Restore to Draft' })).toBeNull();
  });

  it('asks before a link drops unsaved edits', async () => {
    show('/dmn-library/discounts');
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('link', { name: 'DMN library' }));
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    expect(screen.getByTestId('canvas')).toBeInTheDocument();
  });
});
