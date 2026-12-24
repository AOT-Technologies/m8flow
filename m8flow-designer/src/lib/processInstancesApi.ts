// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { apiFetch, apiGet, apiPost } from './api';

/**
 * Client for m8flow-backend's `/m8flow/process-instances*` routes.
 * Response shapes read directly from `process_instances_controller.py`/
 * `workflow.list_instances_for_designer`/`get_instance_detail_for_
 * designer`, snake_case (unlike Templates' camelCase) — same convention
 * as this app's other `/m8flow/*` routes (`ProcessModelListItem`,
 * `HomeRecentInstance`, etc. in `lib/api.ts`).
 */

function withQuery(base: string, params: URLSearchParams): string {
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

export type ProcessInstanceListItem = {
  id: number;
  /** Owning tenant. Always sent; `tenant_name` only on all-tenants reads. */
  tenant_id: string;
  tenant_name?: string | null;
  process_model_identifier: string;
  process_model_display_name: string;
  status: string;
  started_by: string;
  started_at: string | null;
  ended_at: string | null;
  /** The caller started this instance / has a task assigned in it. */
  started_by_me?: boolean;
  assigned_to_me?: boolean;
};

export type ProcessInstancePagination = {
  count: number;
  total: number;
  pages: number;
};

export type ProcessInstanceListResponse = {
  results: ProcessInstanceListItem[];
  pagination: ProcessInstancePagination;
};

/** Allowlisted server sort keys — must mirror workflow.py's
 * `_INSTANCE_SORTS`. Kept as a union so the UI's sort <select> can't emit
 * a value the backend would silently ignore. */
export type ProcessInstanceSort = 'newest' | 'oldest' | 'recent_start' | 'status';

/** Narrows to the caller's instances; must mirror workflow.INSTANCE_SCOPES.
 * Callers without tenant-wide read get "mine" when it is omitted. */
export type ProcessInstanceScope = 'mine' | 'started' | 'assigned';

export type ProcessInstanceListFilters = {
  /** A status, or "active" for every live status. */
  status?: string;
  /** Only instances completed since the server's UTC midnight. */
  completed?: 'today';
  search?: string;
  /** Exact initiator-username match; options from fetchProcessInstanceOwners. */
  startedBy?: string;
  scope?: ProcessInstanceScope;
  sort?: ProcessInstanceSort;
  page?: number;
  perPage?: number;
  /** Super-admin only; same convention as fetchProcessModels/fetchTemplates. */
  tenantId?: string | null;
};

export function processInstancesPath(filters: ProcessInstanceListFilters = {}): string {
  const params = new URLSearchParams();
  if (filters.status) params.set('status', filters.status);
  if (filters.completed) params.set('completed', filters.completed);
  if (filters.search) params.set('search', filters.search);
  if (filters.startedBy) params.set('started_by', filters.startedBy);
  if (filters.scope) params.set('scope', filters.scope);
  if (filters.sort) params.set('sort', filters.sort);
  if (filters.page !== undefined) params.set('page', String(filters.page));
  if (filters.perPage !== undefined) params.set('per_page', String(filters.perPage));
  if (filters.tenantId) params.set('tenantId', filters.tenantId);
  const qs = params.toString();
  return qs ? `/m8flow/process-instances?${qs}` : '/m8flow/process-instances';
}

export function fetchProcessInstances(
  filters: ProcessInstanceListFilters = {},
): Promise<ProcessInstanceListResponse> {
  return apiGet<ProcessInstanceListResponse>(processInstancesPath(filters));
}

export type ProcessInstanceOwnerOption = { id: number; username: string };
export type ProcessInstanceOwnersResponse = {
  owners: string[];
  owner_options?: ProcessInstanceOwnerOption[];
};

export function processInstanceOwnersPath(tenantId?: string | null): string {
  const base = '/m8flow/process-instances/owners';
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

/** Distinct initiator usernames for the "started by" filter dropdown. */
export function fetchProcessInstanceOwners(tenantId?: string | null): Promise<string[]> {
  return apiGet<ProcessInstanceOwnersResponse>(processInstanceOwnersPath(tenantId)).then(
    (r) => r.owners ?? [],
  );
}

export function fetchProcessInstanceOwnerOptions(
  tenantId?: string | null,
): Promise<ProcessInstanceOwnerOption[]> {
  return apiGet<ProcessInstanceOwnersResponse>(processInstanceOwnersPath(tenantId)).then(
    (response) => response.owner_options ?? [],
  );
}

export type ProcessInstanceTaskState = {
  guid: string;
  /** Stable identity of this task execution run, used by manual retry. */
  task_run_id?: string | null;
  bpmn_identifier: string;
  bpmn_name: string | null;
  typename: string;
  state: string;
  last_state_change: number | null;
  /** CallActivity only: the BPMN process id it calls (calledElement). */
  called_process_identifier?: string | null;
};

export type ProcessInstanceDetail = {
  id: number;
  tenant_id: string;
  tenant_name?: string | null;
  process_model_identifier: string;
  process_model_display_name: string;
  status: string;
  started_by: string;
  started_at: string | null;
  ended_at: string | null;
  updated_at: string | null;
  last_milestone_bpmn_name: string | null;
  bpmn_xml: string | null;
  tasks: ProcessInstanceTaskState[];
  /** Set when the detail shows a called child process instead of the instance's own. */
  called_process?: { bpmn_process_identifier: string; process_model_identifier: string } | null;
  error_message: string | null;
  has_failed_compensation?: boolean;
  started_by_me?: boolean;
  assigned_to_me?: boolean;
};

export function processInstanceDetailPath(
  id: number,
  tenantId?: string | null,
  toTaskGuid?: string | null,
  bpmnProcessIdentifier?: string | null,
): string {
  const params = new URLSearchParams();
  if (tenantId) params.set('tenantId', tenantId);
  if (toTaskGuid) params.set('to_task_guid', toTaskGuid);
  if (bpmnProcessIdentifier) params.set('bpmn_process_identifier', bpmnProcessIdentifier);
  return withQuery(`/m8flow/process-instances/${id}`, params);
}

export function fetchProcessInstanceDetail(
  id: number,
  tenantId?: string | null,
  toTaskGuid?: string | null,
  bpmnProcessIdentifier?: string | null,
): Promise<ProcessInstanceDetail> {
  return apiGet<ProcessInstanceDetail>(processInstanceDetailPath(id, tenantId, toTaskGuid, bpmnProcessIdentifier));
}

export type TaskRetryAttempt = {
  attempt_number: number;
  outcome: 'running' | 'succeeded' | 'failed';
  started_at: string;
  finished_at: string | null;
  failure_type: string | null;
  failure_message: string | null;
  actor: string | null;
};

export type TaskRetryAvailability = {
  available: boolean;
  reason: string | null;
  attempt_limit: number | null;
  attempts_used: number | null;
  attempts_remaining: number | null;
  attempts: TaskRetryAttempt[];
};

export type TaskRetryResult = {
  id: number;
  status: string;
  task_run_id: string;
};

function taskRetryPath(
  id: number,
  taskRunId: string,
  action: 'retry-availability' | 'retry',
  tenantId?: string | null,
): string {
  const base = `/m8flow/process-instances/${id}/task-runs/${encodeURIComponent(taskRunId)}/${action}`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export function fetchTaskRetryAvailability(
  id: number,
  taskRunId: string,
  tenantId?: string | null,
): Promise<TaskRetryAvailability> {
  return apiGet<TaskRetryAvailability>(taskRetryPath(id, taskRunId, 'retry-availability', tenantId));
}

export async function retryFailedTaskRun(
  id: number,
  taskRunId: string,
  tenantId?: string | null,
): Promise<TaskRetryResult> {
  const response = await apiFetch(taskRetryPath(id, taskRunId, 'retry', tenantId), { method: 'POST' });
  return (await response.json()) as TaskRetryResult;
}

export type DeleteProcessInstanceResult = { id: number; deleted: boolean };

export function deleteProcessInstancePath(id: number, tenantId?: string | null): string {
  const params = new URLSearchParams();
  if (tenantId) params.set('tenantId', tenantId);
  return withQuery(`/m8flow/process-instances/${id}`, params);
}

export async function deleteProcessInstance(
  id: number,
  tenantId?: string | null,
): Promise<DeleteProcessInstanceResult> {
  const response = await apiFetch(deleteProcessInstancePath(id, tenantId), { method: 'DELETE' });
  return (await response.json()) as DeleteProcessInstanceResult;
}

export type ProcessInstanceTaskDetail = ProcessInstanceTaskState & { data: Record<string, unknown> };

export function processInstanceTaskPath(id: number, taskGuid: string, tenantId?: string | null): string {
  const base = `/m8flow/process-instances/${id}/tasks/${encodeURIComponent(taskGuid)}`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export function fetchProcessInstanceTask(
  id: number,
  taskGuid: string,
  tenantId?: string | null,
): Promise<ProcessInstanceTaskDetail> {
  return apiGet<ProcessInstanceTaskDetail>(processInstanceTaskPath(id, taskGuid, tenantId));
}

export type ProcessInstanceEventRow = {
  assignment?: import('./tasksApi').TaskAssignmentEvent;
  /** Null for rows the backend synthesized from task rows (core logs no event for them). */
  id: number | null;
  task_guid: string | null;
  bpmn_process: string | null;
  task_name: string | null;
  task_identifier: string | null;
  task_type: string | null;
  event_type: string;
  retry_attempt_number?: number | null;
  retry_outcome?: 'running' | 'succeeded' | 'failed' | null;
  user: string;
  occurred_at: string | null;
  error_message: string | null;
  /** Cancel reason, on process_instance_cancel_requested rows only. */
  reason?: string | null;
};

export type ProcessInstanceEventFilters = {
  eventType?: string;
  taskType?: string;
  page?: number;
  perPage?: number;
};

export type ProcessInstanceEventFilterOptions = { event_types: string[]; task_types: string[] };

export type ProcessInstanceEventsPage = {
  results: ProcessInstanceEventRow[];
  pagination: ProcessInstancePagination;
  filter_options: ProcessInstanceEventFilterOptions;
};

export function processInstanceEventsPath(
  id: number,
  tenantId?: string | null,
  filters: ProcessInstanceEventFilters = {},
): string {
  const params = new URLSearchParams();
  if (tenantId) params.set('tenantId', tenantId);
  if (filters.eventType) params.set('event_type', filters.eventType);
  if (filters.taskType) params.set('task_type', filters.taskType);
  if (filters.page !== undefined) params.set('page', String(filters.page));
  if (filters.perPage !== undefined) params.set('per_page', String(filters.perPage));
  return withQuery(`/m8flow/process-instances/${id}/events`, params);
}

export function fetchProcessInstanceEvents(
  id: number,
  tenantId?: string | null,
  filters: ProcessInstanceEventFilters = {},
): Promise<ProcessInstanceEventsPage> {
  return apiGet<Partial<ProcessInstanceEventsPage>>(processInstanceEventsPath(id, tenantId, filters)).then(
    (r) => ({
      results: r.results ?? [],
      pagination: r.pagination ?? { count: 0, total: 0, pages: 0 },
      filter_options: r.filter_options ?? { event_types: [], task_types: [] },
    }),
  );
}

export type ProcessInstanceMilestoneRow = {
  milestone: string;
  bpmn_process: string | null;
  started_at: string | null;
};

export type ProcessInstanceMilestonesResponse = {
  results: ProcessInstanceMilestoneRow[];
};

export function processInstanceMilestonesPath(id: number, tenantId?: string | null): string {
  const base = `/m8flow/process-instances/${id}/milestones`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export function fetchProcessInstanceMilestones(
  id: number,
  tenantId?: string | null,
): Promise<ProcessInstanceMilestoneRow[]> {
  return apiGet<ProcessInstanceMilestonesResponse>(processInstanceMilestonesPath(id, tenantId)).then(
    (r) => r.results ?? [],
  );
}

/** Who an open human task is waiting for (backend `_waiting_for`). */
export type WaitingFor = {
  type: 'user' | 'group' | 'initiator' | 'users' | 'unassigned';
  label: string;
  /** Eligible candidates' display names. */
  usernames: string[];
};

export type ProcessInstanceCompletableTaskRow = {
  id: number;
  task_title: string | null;
  task_name: string;
  lane_name: string | null;
  waiting_for?: WaitingFor | null;
};

export type ProcessInstancePendingTaskRow = ProcessInstanceCompletableTaskRow & {
  /** Current user is a candidate — Go is offered. */
  can_complete: boolean;
};

export function fetchProcessInstancePendingTasks(
  id: number,
  tenantId?: string | null,
): Promise<ProcessInstancePendingTaskRow[]> {
  const base = `/m8flow/process-instances/${id}/pending-tasks`;
  const path = tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
  return apiGet<{ results: ProcessInstancePendingTaskRow[] }>(path).then((r) => r.results ?? []);
}

export type ProcessInstanceCompletableTasksResponse = {
  results: ProcessInstanceCompletableTaskRow[];
};

export function processInstanceCompletableTasksPath(id: number, tenantId?: string | null): string {
  const base = `/m8flow/process-instances/${id}/completable-tasks`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export function fetchProcessInstanceCompletableTasks(
  id: number,
  tenantId?: string | null,
): Promise<ProcessInstanceCompletableTaskRow[]> {
  return apiGet<ProcessInstanceCompletableTasksResponse>(
    processInstanceCompletableTasksPath(id, tenantId),
  ).then((r) => r.results ?? []);
}

export type ProcessInstanceCompletedTaskRow = {
  id: number;
  task_title: string | null;
  task_name: string;
  completed_by: string | null;
  updated_at: string | null;
};

export type ProcessInstanceCompletedTasksResponse = {
  completed_by_me: ProcessInstanceCompletedTaskRow[];
  all_completed: ProcessInstanceCompletedTaskRow[];
};

export function processInstanceCompletedTasksPath(id: number, tenantId?: string | null): string {
  const base = `/m8flow/process-instances/${id}/completed-tasks`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export function fetchProcessInstanceCompletedTasks(
  id: number,
  tenantId?: string | null,
): Promise<ProcessInstanceCompletedTasksResponse> {
  return apiGet<ProcessInstanceCompletedTasksResponse>(
    processInstanceCompletedTasksPath(id, tenantId),
  ).then((r) => ({
    completed_by_me: r.completed_by_me ?? [],
    all_completed: r.all_completed ?? [],
  }));
}

export type ProcessInstanceLifecycleAction = 'suspend' | 'resume' | 'terminate' | 'cancel' | 'retry';

export type ProcessInstanceLifecycleResult = {
  id: number;
  status: string;
};

export function processInstanceLifecyclePath(
  id: number,
  action: ProcessInstanceLifecycleAction,
  tenantId?: string | null,
): string {
  const base = `/m8flow/process-instances/${id}/${action}`;
  return tenantId ? `${base}?tenantId=${encodeURIComponent(tenantId)}` : base;
}

export async function postProcessInstanceLifecycle(
  id: number,
  action: ProcessInstanceLifecycleAction,
  tenantId?: string | null,
  body?: { reason?: string },
): Promise<ProcessInstanceLifecycleResult> {
  const path = processInstanceLifecyclePath(id, action, tenantId);
  if (body) return apiPost<ProcessInstanceLifecycleResult>(path, body);
  const response = await apiFetch(path, { method: 'POST' });
  return (await response.json()) as ProcessInstanceLifecycleResult;
}
