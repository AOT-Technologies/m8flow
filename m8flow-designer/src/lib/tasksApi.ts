// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { apiFetch, apiGet, apiPost, checkPermissions } from './api';

/**
 * Client for m8flow-backend's `/m8flow/task-review*` routes (the Task
 * Review inbox + composite detail + submit). Response shapes read directly
 * from `routes/task_review_controller.py` and the frozen contract
 * (`.scratch/task-review/assets/03-api-contract.md`), snake_case like the
 * app's other `/m8flow/*` clients. Timestamps are UTC ISO-8601 values; the
 * backend resolves user ids to display names (never leaks ids) and returns
 * raw `event_type` enums — this app owns the wording/formatting.
 */

// ---------------------------------------------------------------------------
// Inbox list
// ---------------------------------------------------------------------------

export type TaskReviewListItem = {
  /** human_task id — the detail route key (`/task-review/:taskId`). */
  id: number;
  task_title: string | null;
  task_name: string;
  process_model_display_name: string;
  process_instance_id: number;
  /** Process initiator display name, or null. */
  submitted_by: string | null;
  /** Raw task status enum (e.g. READY / CLAIMED). */
  status: string;
  created_at: string | null;
  /** Tenant name (present for the super-admin cross-tenant view). */
  tenant_name: string | null;
  assigned_to?: string | null;
  assigned_to_me?: boolean;
  claimed_at?: string | null;
};

export type TaskReviewPagination = {
  page: number;
  per_page: number;
  total: number;
};

export type TaskReviewListResponse = {
  results: TaskReviewListItem[];
  pagination: TaskReviewPagination;
  /** Caller may assign unclaimed tasks and act on others' claims (tenant-admin, super-admin). */
  can_manage_assignments?: boolean;
};

export type TaskReviewListFilters = {
  page?: number;
  perPage?: number;
  /** Super-admin only; same convention as fetchProcessInstances. */
  tenantId?: string | null;
  /** Created-time order; backend default is `newest`. */
  sort?: TaskReviewSort;
  assignment?: TaskReviewAssignmentFilter;
};

export type TaskReviewSort = 'newest' | 'oldest';
export type TaskReviewAssignmentFilter = 'all' | 'unassigned' | 'mine' | 'team';

export function taskReviewListPath(filters: TaskReviewListFilters = {}): string {
  const params = new URLSearchParams();
  if (filters.page !== undefined) params.set('page', String(filters.page));
  if (filters.perPage !== undefined) params.set('per_page', String(filters.perPage));
  if (filters.tenantId) params.set('tenantId', filters.tenantId);
  if (filters.sort) params.set('sort', filters.sort);
  if (filters.assignment && filters.assignment !== 'all') params.set('assignment', filters.assignment);
  const qs = params.toString();
  return qs ? `/m8flow/task-review?${qs}` : '/m8flow/task-review';
}

export function fetchTaskReviewList(
  filters: TaskReviewListFilters = {},
): Promise<TaskReviewListResponse> {
  return apiGet<TaskReviewListResponse>(taskReviewListPath(filters));
}

// ---------------------------------------------------------------------------
// Composite detail
// ---------------------------------------------------------------------------

/** Raw `event_type` enum from core's ProcessInstanceEventModel. Known values
 * listed for autocomplete; `(string & {})` keeps it open to ones core adds. */
export type TaskReviewEventType =
  | 'process_instance_created'
  | 'process_instance_completed'
  | 'task_completed'
  | 'task_failed'
  | 'task_cancelled'
  | (string & {});

export type TaskReviewTaskHeader = {
  id: number;
  /** The task's tenant; super-admins pass it as `tenantId` on follow-up calls. */
  tenant_id?: string;
  task_title: string | null;
  task_name: string;
  task_type: string;
  status: string;
  completed: boolean;
  process_model_display_name: string;
  bpmn_process_identifier: string;
  submitted_by: string | null;
  created_at: string | null;
  assigned_to?: string | null;
  assigned_to_me?: boolean;
  claimed_at?: string | null;
};

/** Editable form for the review task: JSON schema + optional ui-schema +
 * the initial values, rendered as an editable form the reviewer fills in. */
export type TaskReviewForm = {
  schema: Record<string, unknown>;
  ui_schema: Record<string, unknown> | null;
  values: Record<string, unknown>;
};

/** One reviewer outcome, derived from the BPMN gateway flows. `value` is the
 * reserved `outcome` variable value; `label` is the flow name. `[]` = a
 * linear task (render a single generic Submit). */
export type TaskReviewOutcome = {
  value: string;
  label: string;
};

export type TaskReviewApprovalNode = {
  /** Owner/completer display name, or null for system-completed tasks. */
  name: string | null;
  status: string;
  completed: boolean;
  is_current: boolean;
  lane_name: string | null;
  completed_at: string | null;
};

export type TaskReviewActivityEvent = {
  id?: number;
  assignment?: TaskAssignmentEvent;
  event_type: TaskReviewEventType;
  /** Actor display name, or null for system events. */
  actor_name: string | null;
  occurred_at: string;
  task_guid: string | null;
  task_title: string | null;
};

export type TaskAssignmentEvent = {
  from_name: string | null;
  to_name: string | null;
  comment?: string | null;
  override?: boolean;
};

export type TaskReviewInstanceSummary = {
  id: number;
  status: string | null;
  started_at: string | null;
  last_milestone_bpmn_name: string | null;
  /** Frontend route to the full process-instance detail; null when the caller
   * may not open that instance (e.g. a submitter on someone else's). */
  detail_path: string | null;
};

export type TaskReviewDetail = {
  task: TaskReviewTaskHeader;
  form: TaskReviewForm;
  /** Authored `instructionsForEndUser` text (plain), or null when none. */
  instructions?: string | null;
  outcomes: TaskReviewOutcome[];
  approval_chain: TaskReviewApprovalNode[];
  activity: TaskReviewActivityEvent[];
  instance: TaskReviewInstanceSummary;
};

/** Detail is scoped by the `m8flow_selected_tenant` cookie server-side (no
 * `tenantId` query param, unlike the list); a super-admin with no cookie reads
 * the task in its own tenant. */
export function taskReviewDetailPath(taskId: number): string {
  return `/m8flow/task-review/${taskId}`;
}

export function fetchTaskReviewDetail(taskId: number): Promise<TaskReviewDetail> {
  return apiGet<TaskReviewDetail>(taskReviewDetailPath(taskId));
}

// ---------------------------------------------------------------------------
// Submit (atomic claim-then-complete)
// ---------------------------------------------------------------------------

/**
 * Submit body: the filled-in task-form values plus, for a gateway task, the
 * reserved `outcome` value. The form fields come straight from the task's JSON
 * schema, so the payload is open-ended (`Record<string, unknown>`).
 */
export type SubmitTaskReviewPayload = { outcome?: string } & Record<string, unknown>;

export type SubmitTaskReviewResponse = {
  process_instance_id: number;
  /** The process instance's status after the task completed (e.g. "complete",
   * "user_input_required" when the workflow advanced to its next step). */
  process_status: string | null;
  /** True only when the whole process finished (status === "complete"). */
  process_complete: boolean;
  /** Human-readable success message ("Task completed. …"). */
  message: string;
};

export function taskReviewSubmitPath(taskId: number): string {
  return `/m8flow/task-review/${taskId}/submit`;
}

export async function submitTaskReview(
  taskId: number,
  payload: SubmitTaskReviewPayload = {},
): Promise<SubmitTaskReviewResponse> {
  const response = await apiFetch(taskReviewSubmitPath(taskId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return (await response.json()) as SubmitTaskReviewResponse;
}

const taskActions = ['claim', 'unclaim', 'reassign', 'take-over', 'submit-claimed'] as const;
export type TaskAssignmentAction = typeof taskActions[number];

function taskActionPath(taskId: number, action: TaskAssignmentAction | 'assignees'): string {
  return `${taskReviewDetailPath(taskId)}/${action}`;
}

/** Super-admins have no selected-tenant cookie, so their task calls name the
 * task's tenant explicitly; the backend ignores `tenantId` for anyone else. */
function withTenant(path: string, tenantId?: string): string {
  if (!tenantId) return path;
  return `${path}${path.includes('?') ? '&' : '?'}tenantId=${encodeURIComponent(tenantId)}`;
}

export async function checkTaskAssignmentActions(
  taskId: number,
  tenantId?: string,
): Promise<Set<TaskAssignmentAction>> {
  const assignees = taskActionPath(taskId, 'assignees');
  const permissions = await checkPermissions({
    ...Object.fromEntries(taskActions.map((action) => [taskActionPath(taskId, action), ['POST']])),
    [assignees]: ['GET'],
  }, tenantId);
  return new Set(taskActions.filter((action) =>
    permissions[taskActionPath(taskId, action)]?.POST &&
    (action !== 'reassign' || permissions[assignees]?.GET),
  ));
}

export type AssigneeChoice = {
  username: string;
  subject: string;
  name: string;
  /** The task's current assignee. */
  current?: boolean;
};
export type AssigneeChoices = {
  groups: Array<{ id: string; name: string }>;
  group: string | null;
  users: AssigneeChoice[];
};

export function fetchAssigneeChoices(
  taskId: number, group?: string, query?: string, tenantId?: string,
): Promise<AssigneeChoices> {
  const params = new URLSearchParams();
  if (group) params.set('group', group);
  if (query) params.set('query', query);
  if (tenantId) params.set('tenantId', tenantId);
  const search = params.toString();
  return apiGet<AssigneeChoices>(`${taskActionPath(taskId, 'assignees')}${search ? `?${search}` : ''}`);
}

export function changeTaskAssignment(
  taskId: number,
  action: TaskAssignmentAction,
  body: Record<string, unknown> = {},
  tenantId?: string,
): Promise<unknown> {
  return apiPost(withTenant(taskActionPath(taskId, action), tenantId), body);
}
