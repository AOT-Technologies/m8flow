// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import '@/i18n';
import { startProcessInstance, type CollaborationParticipant } from '@/lib/api';
import { useProcessStart } from './useProcessStart';

vi.mock('@/lib/api', () => ({ startProcessInstance: vi.fn().mockResolvedValue({ id: 12 }) }));

function Harness({ participants, conditions }: { participants?: CollaborationParticipant[]; conditions?: string[] }) {
  const { start, picker } = useProcessStart();
  return (
    <>
      <button onClick={() => void start('orders:collaboration', 'orders', participants, conditions)}>Open start</button>
      {picker}
    </>
  );
}

it('starts single-process models directly', async () => {
  vi.clearAllMocks();
  render(<Harness />);
  await userEvent.click(screen.getByRole('button', { name: 'Open start' }));
  expect(startProcessInstance).toHaveBeenCalledWith('orders:collaboration', 'orders');
});

it('selects a manual pool and forwards the exact correlation key', async () => {
  vi.clearAllMocks();
  render(<Harness participants={[
    { id: 'Order', name: 'Order', startable: true },
    { id: 'Fulfilment', name: 'Fulfilment', startable: false },
  ]} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'Open start' }));
  expect(startProcessInstance).not.toHaveBeenCalled();
  expect(screen.getByRole('option', { name: /Fulfilment/ })).toBeDisabled();
  await user.selectOptions(screen.getByRole('combobox', { name: 'Executable pool' }), 'Order');
  await user.type(screen.getByLabelText(/Correlation key/), 'Order 123');
  await user.click(screen.getByRole('button', { name: 'Start' }));
  expect(startProcessInstance).toHaveBeenCalledWith('orders:collaboration', 'orders', {
    bpmn_process_id: 'Order',
    collaboration_correlation_key: 'Order 123',
  });
});

it('asks for start data when the process starts on a condition', async () => {
  vi.clearAllMocks();
  render(<Harness conditions={['stock_level < 10']} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'Open start' }));
  expect(startProcessInstance).not.toHaveBeenCalled();
  expect(screen.getByText('stock_level < 10')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
  await user.type(screen.getByRole('textbox', { name: 'Variable' }), 'stock_level');
  await user.type(screen.getByRole('textbox', { name: 'Value' }), '5');
  await user.click(screen.getByRole('button', { name: 'Start' }));
  expect(startProcessInstance).toHaveBeenCalledWith('orders:collaboration', 'orders', {
    variables: { stock_level: 5 },
  });
});

it('sends quoted values as text and other text unchanged', async () => {
  vi.clearAllMocks();
  render(<Harness conditions={['reference == "123"']} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'Open start' }));
  await user.type(screen.getByRole('textbox', { name: 'Variable' }), 'reference');
  await user.type(screen.getByRole('textbox', { name: 'Value' }), '"123"');
  await user.click(screen.getByRole('button', { name: 'Add variable' }));
  await user.type(screen.getAllByRole('textbox', { name: 'Variable' })[1], 'owner');
  await user.type(screen.getAllByRole('textbox', { name: 'Value' })[1], 'Ann Lee');
  await user.click(screen.getByRole('button', { name: 'Start' }));
  expect(startProcessInstance).toHaveBeenCalledWith('orders:collaboration', 'orders', {
    variables: { reference: '123', owner: 'Ann Lee' },
  });
});
