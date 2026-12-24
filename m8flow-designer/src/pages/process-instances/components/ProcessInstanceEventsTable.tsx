// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react';
import { AlertCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';

import i18n from '@/i18n';
import {
  fetchProcessInstanceEvents,
  type ProcessInstanceEventFilterOptions,
  type ProcessInstanceEventRow,
} from '@/lib/processInstancesApi';
import { DataTable, type DataTableColumn } from '@/components/library/data-table/DataTable';
import { Modal } from '@/components/library/modal/Modal';
import { Pagination } from '@/components/library/pagination/Pagination';
import { Pill } from '@/components/library/pill/Pill';
import { SortDropdown } from '@/components/library/sort-dropdown/SortDropdown';
import { Card } from '@/components/ui/card';

export type ProcessInstanceEventsTableProps = {
  instanceId: number;
  tenantId?: string | null;
  /** When set, skip the network fetch (page-shell prototype / tests). */
  events?: ProcessInstanceEventRow[] | null;
};

const PER_PAGE_OPTIONS = [25, 50, 100];
const DEFAULT_PER_PAGE = 50;
const FAILED_EVENT_TYPES = new Set(['task_failed', 'process_instance_error', 'task_retry_failed']);
/** Events whose task finished at that moment — the backend accepts only
 * COMPLETED / ERROR tasks for `to_task_guid`. */
const TIME_TRAVEL_EVENT_TYPES = new Set(['task_completed', 'task_failed']);
const NO_OPTIONS: ProcessInstanceEventFilterOptions = { event_types: [], task_types: [] };

function cell(value: string | null | undefined): string {
  const trimmed = value?.trim();
  return trimmed ? trimmed : '—';
}

/** UTC `YYYY-MM-DD HH:MM:SS` matching the mockup clock. */
function formatEventTimestamp(timestamp: string | null | undefined): string {
  if (timestamp == null) {
    return '—';
  }
  const d = new Date(timestamp);
  if (Number.isNaN(d.getTime())) {
    return '—';
  }
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

function options(values: string[], anyLabel: string) {
  return [{ value: '', label: anyLabel }, ...values.map((value) => ({ value, label: value }))];
}

/**
 * Events tab body for process instance detail. Fetches
 * GET /m8flow/process-instances/{id}/events (paged, filterable).
 * Task-completion/failure timestamps link to `?to_task_guid=` (the page
 * re-renders the diagram as of that task); failed events open their
 * recorded error.
 */
export function ProcessInstanceEventsTable({
  instanceId,
  tenantId = null,
  events: eventsOverride,
}: ProcessInstanceEventsTableProps) {
  const { t } = useTranslation();
  const [events, setEvents] = useState<ProcessInstanceEventRow[]>(eventsOverride ?? []);
  const [total, setTotal] = useState(eventsOverride?.length ?? 0);
  const [filterOptions, setFilterOptions] = useState<ProcessInstanceEventFilterOptions>(NO_OPTIONS);
  const [eventType, setEventType] = useState('');
  const [taskType, setTaskType] = useState('');
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(DEFAULT_PER_PAGE);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(eventsOverride === undefined);
  const [errorEvent, setErrorEvent] = useState<ProcessInstanceEventRow | null>(null);

  useEffect(() => {
    if (eventsOverride !== undefined) {
      setEvents(eventsOverride ?? []);
      setTotal(eventsOverride?.length ?? 0);
      setLoading(false);
      setError(null);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchProcessInstanceEvents(instanceId, tenantId, { eventType, taskType, page, perPage })
      .then((payload) => {
        if (cancelled) return;
        setEvents(payload.results);
        setTotal(payload.pagination.total);
        setFilterOptions(payload.filter_options);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : i18n.t('processInstances.events.loadError'));
          setEvents([]);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [instanceId, tenantId, eventsOverride, eventType, taskType, page, perPage]);

  const columns: DataTableColumn<ProcessInstanceEventRow>[] = [
    {
      key: 'id',
      header: t('processInstances.fields.id'),
      width: 'minmax(50px,60px)',
      className: 'font-mono text-[13px] font-medium text-info',
      render: (event) => event.id ?? '—',
    },
    {
      key: 'bpmn_process',
      header: t('processInstances.fields.bpmnProcess'),
      width: 'minmax(200px,2.2fr)',
      className: 'min-w-0 break-all font-mono text-[12px] text-muted-foreground',
      render: (event) => cell(event.bpmn_process),
    },
    {
      key: 'task_name',
      header: t('processInstances.fields.taskName'),
      width: 'minmax(0,120px)',
      className: 'text-[13px]',
      render: (event) => cell(event.task_name),
    },
    {
      key: 'task_identifier',
      header: t('processInstances.events.taskIdentifier'),
      width: 'minmax(0,130px)',
      className: 'break-words text-[13px] text-muted-foreground',
      render: (event) => cell(event.task_identifier),
    },
    {
      key: 'task_type',
      header: t('processInstances.fields.taskType'),
      width: 'minmax(0,130px)',
      className: 'break-words text-[13px] text-muted-foreground',
      render: (event) => cell(event.task_type),
    },
    {
      key: 'event_type',
      header: t('processInstances.fields.eventType'),
      width: 'minmax(0,140px)',
      render: (event) => {
        const failed = FAILED_EVENT_TYPES.has(event.event_type);
        const eventLabel =
          event.retry_attempt_number != null
            ? t('processInstances.detail.retry.attempt', {
                number: event.retry_attempt_number,
                outcome: t(`processInstances.detail.retry.outcomes.${event.retry_outcome}`, {
                  defaultValue: event.retry_outcome ?? event.event_type,
                }),
                started: formatEventTimestamp(event.occurred_at),
              })
            : event.event_type;
        const pill = (
          <Pill
            tone={failed ? 'error' : 'success'}
            dot={false}
            className="min-w-0 max-w-full whitespace-normal text-left leading-tight"
          >
            <span className="min-w-0 break-all">{eventLabel}</span>
          </Pill>
        );
        if (event.assignment) {
          return (
            <div className="space-y-1">
              {pill}
              <p className="break-words text-xs text-muted-foreground">
                {t('taskReview.assignment.transition', {
                  from: event.assignment.from_name ?? t('taskReview.assignment.unassigned'),
                  to: event.assignment.to_name ?? t('taskReview.assignment.unassigned'),
                })}
                {event.assignment.comment ? ` · ${event.assignment.comment}` : ''}
              </p>
            </div>
          );
        }
        if (event.reason) {
          return (
            <div className="flex min-w-0 flex-col items-start gap-1">
              {pill}
              <span className="break-words text-[12.5px] text-muted-foreground">
                {t('processInstances.events.cancelReason', { reason: event.reason })}
              </span>
            </div>
          );
        }
        if (!failed) return pill;
        return (
          <button
            type="button"
            title={event.retry_attempt_number != null ? eventLabel : t('processInstances.events.hasError')}
            className="inline-flex min-w-0 max-w-full items-center gap-1"
            onClick={() => setErrorEvent(event)}
          >
            <AlertCircle aria-hidden="true" className="size-3.5 shrink-0 text-destructive" />
            {pill}
          </button>
        );
      },
    },
    {
      key: 'user',
      header: t('processInstances.events.user'),
      width: 'minmax(0,90px)',
      className: 'text-[13px] text-muted-foreground italic',
      render: (event) => event.user,
    },
    {
      key: 'occurred_at',
      header: t('processInstances.fields.timestamp'),
      width: 'minmax(0,150px)',
      render: (event) => {
        const stamp = (
          <time
            className="font-mono text-[12.5px] text-foreground"
            dateTime={event.occurred_at != null ? new Date(event.occurred_at).toISOString() : undefined}
          >
            {formatEventTimestamp(event.occurred_at)}
          </time>
        );
        if (!event.task_guid || !TIME_TRAVEL_EVENT_TYPES.has(event.event_type)) return stamp;
        return (
          <Link
            to={{ search: `?to_task_guid=${encodeURIComponent(event.task_guid)}` }}
            title={t('processInstances.events.viewStateWhenCompleted')}
            className="hover:underline [&>time]:text-info"
          >
            {stamp}
          </Link>
        );
      },
    },
  ];

  return (
    <>
      {eventsOverride === undefined ? (
        <div className="mb-[18px] flex flex-wrap items-center gap-2.5">
          <SortDropdown
            label={t('processInstances.fields.eventType')}
            options={options(filterOptions.event_types, t('processInstances.events.anyEventType'))}
            value={eventType}
            onChange={(value) => {
              setEventType(value);
              setPage(1);
            }}
            className="min-w-0"
          />
          <SortDropdown
            label={t('processInstances.fields.taskType')}
            options={options(filterOptions.task_types, t('processInstances.events.anyTaskType'))}
            value={taskType}
            onChange={(value) => {
              setTaskType(value);
              setPage(1);
            }}
            className="min-w-0"
          />
        </div>
      ) : null}

      <Card variant="bordered" className="overflow-x-auto">
        {error ? (
          <p className="px-[22px] py-4 text-sm text-destructive" role="alert">
            {error}
          </p>
        ) : null}

        {loading ? (
          <p className="px-[22px] py-8 text-sm text-muted-foreground" aria-busy="true">
            {t('processInstances.events.loading')}
          </p>
        ) : (
          <DataTable
            columns={columns}
            rows={events}
            getRowKey={(event) =>
              event.id
              ?? (event.retry_attempt_number != null
                ? `retry-${event.task_guid}-${event.retry_attempt_number}`
                : `task-${event.task_guid}-${event.event_type}`)
            }
            emptyState=""
            minWidth="1080px"
          />
        )}

        {!loading && total > 0 && eventsOverride === undefined ? (
          <div className="px-[22px] py-3.5">
            <Pagination
              page={page}
              onPageChange={setPage}
              totalItems={total}
              pageSize={perPage}
              pageSizeOptions={PER_PAGE_OPTIONS}
              onPageSizeChange={(size) => {
                setPerPage(size);
                setPage(1);
              }}
            />
          </div>
        ) : null}
      </Card>

      <Modal
        open={errorEvent !== null}
        onOpenChange={(open) => {
          if (!open) setErrorEvent(null);
        }}
        title={t('processInstances.events.errorDetails.title')}
      >
        {errorEvent ? (
          <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[13.5px]">
            <dt className="text-muted-foreground">{t('processInstances.fields.eventType')}</dt>
            <dd>{errorEvent.event_type}</dd>
            <dt className="text-muted-foreground">{t('processInstances.fields.taskName')}</dt>
            <dd>{cell(errorEvent.task_name)}</dd>
            <dt className="text-muted-foreground">{t('processInstances.events.errorDetails.taskId')}</dt>
            <dd className="font-mono text-[12.5px]">{cell(errorEvent.task_identifier)}</dd>
            <dt className="text-muted-foreground">{t('processInstances.fields.taskType')}</dt>
            <dd>{cell(errorEvent.task_type)}</dd>
            <dt className="text-muted-foreground">{t('processInstances.fields.timestamp')}</dt>
            <dd className="font-mono text-[12.5px]">{formatEventTimestamp(errorEvent.occurred_at)}</dd>
            <dt className="text-muted-foreground">{t('processInstances.events.errorDetails.message')}</dt>
            <dd className="whitespace-pre-wrap break-words">
              {errorEvent.error_message ?? t('processInstances.events.errorDetails.noMessage')}
            </dd>
          </dl>
        ) : null}
      </Modal>
    </>
  );
}
