// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { ApiError } from '@/lib/api';
import { formatDateTime } from '@/lib/relativeTime';
import {
  changeTaskAssignment,
  fetchAssigneeChoices,
  type AssigneeChoices,
  type TaskAssignmentAction,
  type TaskReviewTaskHeader,
} from '@/lib/tasksApi';

type Props = {
  taskId: number;
  /** The task's tenant, set only for a super-admin (who has no tenant cookie). */
  tenantId?: string;
  task: Pick<TaskReviewTaskHeader, 'assigned_to' | 'assigned_to_me' | 'claimed_at'>;
  /** Actions the backend allows (`permissions-check`); empty = read-only card. */
  actions: Set<TaskAssignmentAction>;
  disabled: boolean;
  /** The task form has edits that releasing the task would discard. */
  formDirty?: boolean;
  onRefresh: (message?: string) => void;
  onBusy: (busy: boolean) => void;
};

type ConfirmedAction = Extract<TaskAssignmentAction, 'unclaim' | 'take-over'>;

/**
 * Sidebar card: who holds the task and, when permitted, Claim / Release /
 * Return to queue / Reassign… / Take over. Claim and reassign are independent:
 * reassign opens a dialog and works on unclaimed tasks too when the backend
 * allows it. Release, Return to queue and Take over confirm first.
 */
export default function TaskAssignmentCard({
  taskId, tenantId, task, actions, disabled, formDirty = false, onRefresh, onBusy,
}: Props) {
  const { t } = useTranslation();
  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirming, setConfirming] = useState<ConfirmedAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const owner = task.assigned_to_me ? t('taskReview.assignment.me') : task.assigned_to;
  // The backend allows a non-owner unclaim only as an admin return to queue.
  const unclaimLabel = task.assigned_to_me
    ? t('taskReview.assignment.unclaim')
    : t('taskReview.assignment.returnToQueue');

  async function run(action: TaskAssignmentAction, body: Record<string, unknown> = {}): Promise<boolean> {
    setError(null);
    onBusy(true);
    try {
      await changeTaskAssignment(taskId, action, body, tenantId);
      onRefresh();
      return true;
    } catch (err) {
      const message = err instanceof Error ? err.message : t('taskReview.assignment.updateError');
      // 403/409: the task changed under us; reload so the card shows the truth.
      if (err instanceof ApiError && (err.status === 403 || err.status === 409)) {
        onRefresh(message);
        return true;
      }
      setError(message);
      return false;
    } finally {
      onBusy(false);
    }
  }

  return (
    <Card variant="bordered">
      <div className="border-b border-border px-6 py-4">
        <h2 className="font-display text-lg">{t('taskReview.assignment.title')}</h2>
      </div>
      <div className="space-y-4 p-6">
        <p className="text-sm" data-testid="task-assignment-status">
          {owner ? (
            <>
              <span className="font-medium text-foreground">
                {t('taskReview.assignment.withOwner', { name: owner })}
              </span>
              {task.claimed_at ? (
                <span className="block text-xs text-muted-foreground">
                  {t('taskReview.assignment.since', { time: formatDateTime(task.claimed_at) })}
                </span>
              ) : null}
            </>
          ) : (
            <span className="text-muted-foreground">{t('taskReview.assignment.unassignedHint')}</span>
          )}
        </p>
        {actions.size > 0 ? (
          <div className="flex flex-wrap gap-2">
            {actions.has('claim') ? (
              <Button type="button" variant="pill" size="pill" disabled={disabled} onClick={() => void run('claim')}>
                {t('taskReview.assignment.claim')}
              </Button>
            ) : null}
            {actions.has('unclaim') ? (
              <Button type="button" variant="pill-outline" size="pill" disabled={disabled}
                onClick={() => setConfirming('unclaim')}>
                {unclaimLabel}
              </Button>
            ) : null}
            {actions.has('reassign') ? (
              <Button type="button" variant="pill-outline" size="pill" disabled={disabled} onClick={() => setDialogOpen(true)}>
                {owner ? t('taskReview.assignment.reassignAction') : t('taskReview.assignment.assignAction')}
              </Button>
            ) : null}
            {actions.has('take-over') ? (
              <Button type="button" variant="pill-outline" size="pill" disabled={disabled}
                onClick={() => setConfirming('take-over')}>
                {t('taskReview.assignment.takeOver')}
              </Button>
            ) : null}
          </div>
        ) : null}
        {error ? <p className="text-sm text-destructive" role="alert">{error}</p> : null}
      </div>
      {confirming ? (
        <Dialog open onOpenChange={(open) => { if (!open && !disabled) setConfirming(null); }}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>
                {confirming === 'take-over'
                  ? t('taskReview.assignment.confirm.takeOverTitle')
                  : task.assigned_to_me
                    ? t('taskReview.assignment.confirm.releaseTitle')
                    : t('taskReview.assignment.confirm.returnTitle')}
              </DialogTitle>
              <DialogDescription>
                {confirming === 'take-over'
                  ? t('taskReview.assignment.confirm.takeOverBody', { name: owner })
                  : task.assigned_to_me
                    ? t('taskReview.assignment.confirm.releaseBody')
                    : t('taskReview.assignment.confirm.returnBody', { name: owner })}
              </DialogDescription>
            </DialogHeader>
            {confirming === 'unclaim' && task.assigned_to_me && formDirty ? (
              <p className="text-sm text-destructive">{t('taskReview.assignment.confirm.unsavedChanges')}</p>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="ghost" disabled={disabled} onClick={() => setConfirming(null)}>
                {t('common.cancel')}
              </Button>
              <Button type="button" disabled={disabled} onClick={() => {
                void run(confirming).then((done) => { if (done) setConfirming(null); });
              }}>
                {confirming === 'take-over' ? t('taskReview.assignment.takeOver') : unclaimLabel}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      ) : null}
      {dialogOpen ? (
        <ReassignDialog
          taskId={taskId}
          tenantId={tenantId}
          assigned={Boolean(owner)}
          disabled={disabled}
          onClose={() => setDialogOpen(false)}
          onSubmit={async (body) => {
            if (await run('reassign', body)) setDialogOpen(false);
          }}
        />
      ) : null}
    </Card>
  );
}

function ReassignDialog({ taskId, tenantId, assigned, disabled, onClose, onSubmit }: {
  taskId: number;
  tenantId?: string;
  assigned: boolean;
  disabled: boolean;
  onClose: () => void;
  onSubmit: (body: Record<string, unknown>) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [choices, setChoices] = useState<AssigneeChoices | null>(null);
  const [group, setGroup] = useState('');
  const [query, setQuery] = useState('');
  const [subject, setSubject] = useState('');
  const [comment, setComment] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setLoading(true);
      setError(null);
      fetchAssigneeChoices(taskId, group, query, tenantId)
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
  }, [group, query, t, taskId, tenantId]);

  const selected = choices?.users.find((user) => user.subject === subject);

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !disabled) onClose(); }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>
            {assigned ? t('taskReview.assignment.reassignTitle') : t('taskReview.assignment.assignTitle')}
          </DialogTitle>
          <DialogDescription>{t('taskReview.assignment.dialogDescription')}</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (!selected || !choices?.group) return;
            void onSubmit({
              group: choices.group, username: selected.username, subject, comment: comment.trim() || null,
            });
          }}
        >
          {choices && choices.groups.length > 1 ? (
            <label className="grid gap-1">
              {t('taskReview.assignment.group')}
              <select className="rounded-md border bg-background p-2" value={group || choices.group || ''}
                disabled={disabled} onChange={(event) => { setGroup(event.target.value); setSubject(''); }}>
                <option value="" disabled>{t('taskReview.assignment.selectGroup')}</option>
                {choices.groups.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
            </label>
          ) : null}
          <input className="rounded-md border bg-background p-2" value={query} type="search"
            aria-label={t('taskReview.assignment.searchUsers')} placeholder={t('taskReview.assignment.searchUsers')}
            onChange={(event) => { setQuery(event.target.value); setSubject(''); }} />
          <fieldset className="max-h-56 overflow-y-auto rounded-md border" aria-busy={loading}>
            <legend className="sr-only">{t('taskReview.assignment.selectUser')}</legend>
            {loading && !choices ? (
              <p className="p-3 text-muted-foreground">{t('common.loading')}</p>
            ) : choices?.users.length ? (
              choices.users.map((user) => (
                <label key={user.subject}
                  className="flex cursor-pointer items-center gap-2 border-b px-3 py-2 last:border-b-0 hover:bg-muted">
                  <input type="radio" name="assignee" value={user.subject} checked={subject === user.subject}
                    disabled={disabled} onChange={() => setSubject(user.subject)} />
                  <span className="min-w-0 truncate">
                    {user.name}
                    {user.name !== user.username ? (
                      <span className="ml-1 text-xs text-muted-foreground">{user.username}</span>
                    ) : null}
                  </span>
                  {user.current ? (
                    <span className="ml-auto shrink-0 rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">
                      {t('taskReview.assignment.current')}
                    </span>
                  ) : null}
                </label>
              ))
            ) : (
              <p className="p-3 text-muted-foreground">{t('taskReview.assignment.noUsers')}</p>
            )}
          </fieldset>
          <textarea className="rounded-md border bg-background p-2" maxLength={2000} rows={3} value={comment}
            aria-label={t('taskReview.assignment.comment')} placeholder={t('taskReview.assignment.comment')}
            onChange={(event) => setComment(event.target.value)} />
          {error ? <p className="text-destructive" role="alert">{error}</p> : null}
          <DialogFooter>
            <Button type="button" variant="ghost" disabled={disabled} onClick={onClose}>{t('common.cancel')}</Button>
            <Button type="submit" disabled={disabled || loading || !selected}>
              {assigned ? t('taskReview.assignment.reassign') : t('taskReview.assignment.assign')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
