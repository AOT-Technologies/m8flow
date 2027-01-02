// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useId, useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { FileText, Upload, X } from 'lucide-react';

import { Alert } from '@/components/library/alert/Alert';
import { Modal } from '@/components/library/modal/Modal';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { dmnErrorMessage, type DmnLibraryItem } from '@/lib/dmnLibraryApi';
import { cn } from '@/lib/utils';

export type DmnDetails = { key: string; display_name: string; description: string; dmn_xml?: string };

/** Creates a DMN, or edits the name and description of `entry`. */
export function DmnDetailsDialog({ entry, onClose, onSubmit }: {
  entry?: DmnLibraryItem;
  onClose: () => void;
  onSubmit: (details: DmnDetails) => Promise<void>;
}) {
  const { t } = useTranslation();
  const id = useId();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = new FormData(event.currentTarget);
    setSaving(true);
    setError(null);
    try {
      await onSubmit({
        key: entry?.key ?? String(form.get('key')),
        display_name: String(form.get('name')).trim(),
        description: String(form.get('description')).trim(),
        ...(file ? { dmn_xml: await file.text() } : {}),
      });
    } catch (err) {
      setError(dmnErrorMessage(err, t('dmnLibrary.failed')));
      setSaving(false);
    }
  }

  const label = 'mb-1.5 block text-sm font-medium text-foreground';
  return (
    <Modal
      open
      onOpenChange={(open) => { if (!open && !saving) onClose(); }}
      title={entry ? t('dmnLibrary.details') : t('dmnLibrary.new')}
      footer={
        <>
          <Button type="button" variant="pill-outline" size="pill" disabled={saving} onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" form={`${id}-form`} variant="pill" size="pill" disabled={saving}>
            {t(entry ? 'dmnLibrary.save' : 'dmnLibrary.create')}
          </Button>
        </>
      }
    >
      <form id={`${id}-form`} onSubmit={(event) => void submit(event)} className="space-y-4">
        {error ? <Alert tone="error">{error}</Alert> : null}
        <div>
          <label className={label} htmlFor={`${id}-name`}>{t('common.name')}</label>
          <Input id={`${id}-name`} name="name" defaultValue={entry?.display_name} required maxLength={255} autoComplete="off" />
        </div>
        {entry ? null : (
          <div>
            <label className={label} htmlFor={`${id}-key`}>{t('dmnLibrary.key')}</label>
            <Input
              id={`${id}-key`} name="key" required maxLength={100} autoComplete="off" spellCheck={false}
              pattern="[a-z0-9]([a-z0-9\-]*[a-z0-9])?" title={t('dmnLibrary.keyHint')} aria-describedby={`${id}-key-hint`}
            />
            <p id={`${id}-key-hint`} className="mt-1 text-[13px] text-muted-foreground">{t('dmnLibrary.keyHint')}</p>
          </div>
        )}
        <div>
          <label className={label} htmlFor={`${id}-description`}>{t('common.descriptionOptional')}</label>
          <Textarea id={`${id}-description`} name="description" defaultValue={entry?.description} rows={3} />
        </div>
        {entry ? null : (
          <div>
            <label className={label} htmlFor={`${id}-file`}>{t('dmnLibrary.file')}</label>
            <DmnFilePicker id={`${id}-file`} file={file} onChange={setFile} />
          </div>
        )}
      </form>
    </Modal>
  );
}

/** The native file input covers the box unseen, so click, drop and keyboard all stay native. */
function DmnFilePicker({ id, file, onChange }: {
  id: string;
  file: File | null;
  onChange: (file: File | null) => void;
}) {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [wrongType, setWrongType] = useState(false);
  const Icon = file ? FileText : Upload;

  function choose(next: File | null) {
    // `accept` does not stop a dropped file of another type.
    const wrong = next !== null && !next.name.toLowerCase().endsWith('.dmn');
    setWrongType(wrong);
    setDragging(false);
    onChange(wrong ? null : next);
    // Lets the same file be chosen again after it was removed or refused.
    if ((wrong || !next) && input.current) input.current.value = '';
  }

  return (
    <>
      <div
        className={cn(
          'relative flex min-h-16 items-center gap-3 rounded-lg border px-4 py-3 transition-colors',
          'hover:border-info hover:bg-info/10 has-[input:focus-visible]:ring-3 has-[input:focus-visible]:ring-ring/50',
          file ? 'border-input bg-muted/40' : 'border-dashed border-info/70 bg-info/5',
          dragging && 'border-info bg-info/15',
        )}
      >
        <span className="flex size-9 shrink-0 items-center justify-center rounded-full border border-border bg-card text-info">
          <Icon className="size-4" aria-hidden />
        </span>
        <span id={`${id}-hint`} className={cn('min-w-0 text-sm font-medium [overflow-wrap:anywhere]', file ? 'text-foreground' : 'text-info')}>
          {file?.name ?? t('dmnLibrary.fileHint')}
        </span>
        <input
          ref={input} id={id} type="file" accept=".dmn" aria-describedby={`${id}-hint`}
          title={file?.name ?? t('dmnLibrary.fileHint')}
          className="absolute inset-0 size-full cursor-pointer opacity-0"
          onChange={(event) => choose(event.target.files?.[0] ?? null)}
          onDragEnter={() => setDragging(true)}
          onDragLeave={() => setDragging(false)}
          onDrop={() => setDragging(false)}
        />
        {file ? (
          <Button
            type="button" variant="ghost" size="sm" className="relative ml-auto shrink-0 gap-1.5"
            onClick={() => { choose(null); input.current?.focus(); }}
          >
            <X className="size-3.5" aria-hidden />
            {t('common.remove')}
          </Button>
        ) : null}
      </div>
      {wrongType ? <p role="alert" className="mt-1 text-[13px] text-destructive">{t('dmnLibrary.fileWrong')}</p> : null}
    </>
  );
}
