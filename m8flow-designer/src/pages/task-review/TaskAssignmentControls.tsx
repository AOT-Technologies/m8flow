// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { ApiError } from '@/lib/api';
import {
  changeTaskAssignment,
  fetchAssigneeChoices,
  type AssigneeChoices,
  type TaskAssignmentAction,
} from '@/lib/tasksApi';

const transitions = [
  ['claim', 'taskReview.assignment.claim'],
  ['unclaim', 'taskReview.assignment.unclaim'],
  ['take-over', 'taskReview.assignment.takeOver'],
] as const;

type Props = {
  taskId: number;
  actions: Set<TaskAssignmentAction>;
  disabled: boolean;
  onRefresh: (message?: string) => void;
  onBusy: (busy: boolean) => void;
};

export default function TaskAssignmentControls({ taskId, actions, disabled, onRefresh, onBusy }: Props) {
  const { t } = useTranslation();
  const [reassigning, setReassigning] = useState(false);
  const [choices, setChoices] = useState<AssigneeChoices | null>(null);
  const [group, setGroup] = useState('');
  const [query, setQuery] = useState('');
  const [subject, setSubject] = useState('');
  const [comment, setComment] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!reassigning) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setLoading(true);
      setError(null);
      fetchAssigneeChoices(taskId, group, query)
        .then((result) => { if (!cancelled) setChoices(result); })
        .catch((err: unknown) => {
          if (!cancelled) setError(err instanceof Error ? err.message : t('taskReview.assignment.loadError'));
        })
        .finally(() => { if (!cancelled) setLoading(false); });
    }, query ? 250 : 0);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [group, query, reassigning, t, taskId]);

  async function run(action: TaskAssignmentAction) {
    if (disabled || !actions.has(action)) return;
    const user = choices?.users.find((item) => item.subject === subject);
    if (action === 'reassign' && (!user || !choices?.group)) return;
    setError(null);
    onBusy(true);
    try {
      await changeTaskAssignment(taskId, action, action === 'reassign' ? {
        group: choices?.group, username: user?.username, subject, comment: comment.trim() || null,
      } : {});
      setReassigning(false);
      onRefresh();
    } catch (err) {
      const message = err instanceof Error ? err.message : t('taskReview.assignment.updateError');
      if (err instanceof ApiError && (err.status === 403 || err.status === 409)) {
        onRefresh(message);
      } else {
        setError(message);
      }
    } finally {
      onBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {transitions.filter(([action]) => actions.has(action)).map(([action, label]) => (
          <Button key={action} type="button" variant="outline" size="sm" disabled={disabled}
            onClick={() => void run(action)}>{t(label)}</Button>
        ))}
        {actions.has('reassign') && !reassigning ? (
          <Button type="button" variant="outline" size="sm" disabled={disabled}
            onClick={() => setReassigning(true)}>{t('taskReview.assignment.reassign')}</Button>
        ) : null}
      </div>
      {reassigning && actions.has('reassign') ? (
        <div className="flex max-w-lg flex-col gap-2 rounded-lg border p-4">
          <label className="grid gap-1 text-sm">
            {t('taskReview.assignment.group')}
            <select className="rounded-md border bg-background p-2" value={group || choices?.group || ''}
              disabled={disabled || loading} onChange={(event) => {
                setLoading(true);
                setGroup(event.target.value);
                setSubject('');
              }}>
              <option value="" disabled>{t('taskReview.assignment.selectGroup')}</option>
              {choices?.groups.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <input className="rounded-md border bg-background p-2 text-sm" value={query}
            aria-label={t('taskReview.assignment.searchUsers')} placeholder={t('taskReview.assignment.searchUsers')}
            onChange={(event) => { setLoading(true); setQuery(event.target.value); setSubject(''); }} />
          <select className="rounded-md border bg-background p-2 text-sm" value={subject}
            disabled={disabled || loading} aria-label={t('taskReview.assignment.selectUser')}
            onChange={(event) => setSubject(event.target.value)}>
            <option value="" disabled>{t('taskReview.assignment.selectUser')}</option>
            {choices?.users.map((user) => <option key={user.subject} value={user.subject}>{user.name}</option>)}
          </select>
          <textarea className="rounded-md border bg-background p-2 text-sm" maxLength={2000} value={comment}
            aria-label={t('taskReview.assignment.comment')} placeholder={t('taskReview.assignment.comment')}
            onChange={(event) => setComment(event.target.value)} />
          <div className="flex gap-2">
            <Button type="button" disabled={disabled || loading || !subject}
              onClick={() => void run('reassign')}>{t('taskReview.assignment.reassign')}</Button>
            <Button type="button" variant="ghost" disabled={disabled}
              onClick={() => setReassigning(false)}>{t('common.cancel')}</Button>
          </div>
        </div>
      ) : null}
      {error ? <p className="text-sm text-destructive" role="alert">{error}</p> : null}
    </div>
  );
}
