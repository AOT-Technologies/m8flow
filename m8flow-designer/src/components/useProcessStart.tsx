// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { useId, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';

import { Modal } from '@/components/library/modal/Modal';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { startProcessInstance, type CollaborationParticipant, type ProcessStartOptions } from '@/lib/api';

type PickerRequest =
  | { participants: CollaborationParticipant[]; resolve: (options: ProcessStartOptions | null) => void }
  | { conditions: string[]; resolve: (options: ProcessStartOptions | null) => void };

export function useProcessStart() {
  const [request, setRequest] = useState<PickerRequest | null>(null);

  async function start(
    modifiedId: string,
    tenantId: string | null | undefined,
    participants: CollaborationParticipant[] | null | undefined,
    conditions?: string[] | null,
  ) {
    if (!participants && !conditions?.length) return startProcessInstance(modifiedId, tenantId);
    const options = await new Promise<ProcessStartOptions | null>((resolve) => {
      setRequest(participants ? { participants, resolve } : { conditions: conditions ?? [], resolve });
    });
    return options ? startProcessInstance(modifiedId, tenantId, options) : null;
  }

  function onSelect(options: ProcessStartOptions | null) {
    setRequest(null);
    request?.resolve(options);
  }

  const picker = request && ('participants' in request
    ? <ParticipantPicker participants={request.participants} onSelect={onSelect} />
    : <ConditionDataForm conditions={request.conditions} onSelect={onSelect} />);
  return { start, picker };
}

/** A typed start value: numbers and true/false keep their type, and text in
 * double quotes is sent as text (so "123" stays a string). Anything else is text. */
function startValue(text: string): string | number | boolean {
  try {
    const value: unknown = JSON.parse(text.trim());
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return value;
  } catch {
    // Not JSON: plain text.
  }
  return text;
}

/** Start data for a process that only starts when a condition is met. */
function ConditionDataForm({
  conditions,
  onSelect,
}: {
  conditions: string[];
  onSelect: (options: ProcessStartOptions | null) => void;
}) {
  const { t } = useTranslation();
  const formId = useId();
  const [rows, setRows] = useState([{ name: '', value: '' }]);
  const filled = rows.filter((row) => row.name.trim());

  function update(index: number, field: 'name' | 'value', value: string) {
    setRows(rows.map((row, i) => (i === index ? { ...row, [field]: value } : row)));
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!filled.length) return;
    onSelect({ variables: Object.fromEntries(filled.map((row) => [row.name.trim(), startValue(row.value)])) });
  }

  return (
    <Modal
      open
      title={t('common.conditionalStart.title')}
      onOpenChange={(open) => { if (!open) onSelect(null); }}
      footer={
        <>
          <Button type="button" variant="outline" onClick={() => onSelect(null)}>{t('common.cancel')}</Button>
          <Button type="submit" form={formId} disabled={!filled.length}>
            {t('common.conditionalStart.start')}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-4">
        <p className="text-sm text-muted-foreground">{t('common.conditionalStart.hint')}</p>
        <div className="grid gap-1.5">
          <span>{t('common.conditionalStart.condition')}</span>
          {conditions.map((condition) => (
            <code key={condition} className="rounded-md bg-muted px-2 py-1 text-sm">{condition}</code>
          ))}
        </div>
        {rows.map((row, index) => (
          <div key={index} className="grid grid-cols-2 gap-2">
            <Input
              aria-label={t('common.conditionalStart.name')}
              placeholder={t('common.conditionalStart.name')}
              value={row.name}
              maxLength={255}
              pattern="[A-Za-z_][A-Za-z0-9_]*"
              onChange={(event) => update(index, 'name', event.target.value)}
            />
            <Input
              aria-label={t('common.conditionalStart.value')}
              placeholder={t('common.conditionalStart.value')}
              value={row.value}
              maxLength={253}
              onChange={(event) => update(index, 'value', event.target.value)}
            />
          </div>
        ))}
        <p className="text-xs text-muted-foreground">{t('common.conditionalStart.valueHint')}</p>
        <Button
          type="button"
          variant="outline"
          disabled={rows.length >= 50}
          onClick={() => setRows([...rows, { name: '', value: '' }])}
        >
          {t('common.conditionalStart.addVariable')}
        </Button>
      </form>
    </Modal>
  );
}

function ParticipantPicker({
  participants,
  onSelect,
}: {
  participants: CollaborationParticipant[];
  onSelect: (options: ProcessStartOptions | null) => void;
}) {
  const { t } = useTranslation();
  const formId = useId();
  const [processId, setProcessId] = useState('');
  const [key, setKey] = useState('');
  const canStart = participants.some((participant) => participant.id === processId && participant.startable);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!canStart || (key.length > 0 && !key.trim())) return;
    onSelect({
      bpmn_process_id: processId,
      ...(key ? { collaboration_correlation_key: key } : {}),
    });
  }

  return (
    <Modal
      open
      title={t('common.collaborationStart.title')}
      onOpenChange={(open) => { if (!open) onSelect(null); }}
      footer={
        <>
          <Button type="button" variant="outline" onClick={() => onSelect(null)}>{t('common.cancel')}</Button>
          <Button type="submit" form={formId} disabled={!canStart || (key.length > 0 && !key.trim())}>
            {t('common.collaborationStart.start')}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-4">
        <label className="grid gap-1.5">
          {t('common.collaborationStart.participant')}
          <select
            className="h-9 rounded-md border border-input bg-background px-3"
            value={processId}
            onChange={(event) => setProcessId(event.target.value)}
            required
          >
            <option value="">{t('common.select')}</option>
            {participants.map((participant) => (
              <option key={participant.id} value={participant.id} disabled={!participant.startable}>
                {participant.startable
                  ? participant.name
                  : t('common.collaborationStart.eventStart', { name: participant.name })}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1.5">
          {t('common.collaborationStart.correlationKey')}
          <Input value={key} maxLength={255} onChange={(event) => setKey(event.target.value)} />
          <span className="text-xs text-muted-foreground">{t('common.collaborationStart.keyHint')}</span>
        </label>
      </form>
    </Modal>
  );
}
