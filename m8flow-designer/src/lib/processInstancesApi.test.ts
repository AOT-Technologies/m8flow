// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  fetchProcessInstanceEvents,
  deleteProcessInstancePath,
  processInstanceCompletableTasksPath,
  processInstanceCompletedTasksPath,
  processInstanceDetailPath,
  processInstanceEventsPath,
  processInstanceLifecyclePath,
  processInstanceMilestonesPath,
  processInstanceOwnersPath,
  processInstancesPath,
  processInstanceTaskPath,
} from './processInstancesApi';

describe('processInstancesPath', () => {
  it('builds the bare path with no filters', () => {
    expect(processInstancesPath()).toBe('/m8flow/process-instances');
    expect(processInstancesPath({})).toBe('/m8flow/process-instances');
  });

  it('appends filters in declaration order', () => {
    expect(
      processInstancesPath({ status: 'error', search: 'invoice', page: 2, perPage: 10, tenantId: 't1' }),
    ).toBe('/m8flow/process-instances?status=error&search=invoice&page=2&per_page=10&tenantId=t1');
  });

  it('omits unset filters', () => {
    expect(processInstancesPath({ status: 'running' })).toBe(
      '/m8flow/process-instances?status=running',
    );
  });

  it('appends started_by and sort params', () => {
    expect(processInstancesPath({ startedBy: 'amir', sort: 'oldest' })).toBe(
      '/m8flow/process-instances?started_by=amir&sort=oldest',
    );
  });
});

describe('processInstanceOwnersPath', () => {
  it('builds the bare owners path with no tenant', () => {
    expect(processInstanceOwnersPath()).toBe('/m8flow/process-instances/owners');
  });

  it('appends tenantId when set', () => {
    expect(processInstanceOwnersPath('t1')).toBe(
      '/m8flow/process-instances/owners?tenantId=t1',
    );
  });
});

describe('processInstanceDetailPath', () => {
  it('builds the bare path with no tenant', () => {
    expect(processInstanceDetailPath(7)).toBe('/m8flow/process-instances/7');
  });

  it('appends tenantId when set', () => {
    expect(processInstanceDetailPath(7, 't1')).toBe('/m8flow/process-instances/7?tenantId=t1');
  });
});

describe('deleteProcessInstancePath', () => {
  it('builds the delete path and includes a tenant override when provided', () => {
    expect(deleteProcessInstancePath(7)).toBe('/m8flow/process-instances/7');
    expect(deleteProcessInstancePath(7, 'tenant one')).toBe(
      '/m8flow/process-instances/7?tenantId=tenant+one',
    );
  });
});

describe('processInstanceEventsPath', () => {
  it('builds the bare events path with no tenant', () => {
    expect(processInstanceEventsPath(7)).toBe('/m8flow/process-instances/7/events');
  });

  it('appends tenantId when set', () => {
    expect(processInstanceEventsPath(7, 't1')).toBe(
      '/m8flow/process-instances/7/events?tenantId=t1',
    );
  });
});

describe('processInstanceMilestonesPath', () => {
  it('builds the bare milestones path with no tenant', () => {
    expect(processInstanceMilestonesPath(7)).toBe('/m8flow/process-instances/7/milestones');
  });

  it('appends tenantId when set', () => {
    expect(processInstanceMilestonesPath(7, 't1')).toBe(
      '/m8flow/process-instances/7/milestones?tenantId=t1',
    );
  });
});

describe('processInstanceCompletableTasksPath', () => {
  it('builds the bare completable-tasks path with no tenant', () => {
    expect(processInstanceCompletableTasksPath(7)).toBe(
      '/m8flow/process-instances/7/completable-tasks',
    );
  });

  it('appends tenantId when set', () => {
    expect(processInstanceCompletableTasksPath(7, 't1')).toBe(
      '/m8flow/process-instances/7/completable-tasks?tenantId=t1',
    );
  });
});

describe('processInstanceCompletedTasksPath', () => {
  it('builds the bare completed-tasks path with no tenant', () => {
    expect(processInstanceCompletedTasksPath(7)).toBe(
      '/m8flow/process-instances/7/completed-tasks',
    );
  });

  it('appends tenantId when set', () => {
    expect(processInstanceCompletedTasksPath(7, 't1')).toBe(
      '/m8flow/process-instances/7/completed-tasks?tenantId=t1',
    );
  });
});

describe('processInstanceLifecyclePath', () => {
  it('builds suspend, resume, and terminate paths', () => {
    expect(processInstanceLifecyclePath(7, 'suspend')).toBe(
      '/m8flow/process-instances/7/suspend',
    );
    expect(processInstanceLifecyclePath(7, 'resume', 't1')).toBe(
      '/m8flow/process-instances/7/resume?tenantId=t1',
    );
    expect(processInstanceLifecyclePath(7, 'terminate')).toBe(
      '/m8flow/process-instances/7/terminate',
    );
    expect(processInstanceLifecyclePath(7, 'cancel', 't1')).toBe(
      '/m8flow/process-instances/7/cancel?tenantId=t1',
    );
  });
});

describe('processInstanceDetailPath with to_task_guid', () => {
  it('adds to_task_guid after tenantId', () => {
    expect(processInstanceDetailPath(7, 't1', 'g-1')).toBe(
      '/m8flow/process-instances/7?tenantId=t1&to_task_guid=g-1',
    );
    expect(processInstanceDetailPath(7, null, 'g-1')).toBe('/m8flow/process-instances/7?to_task_guid=g-1');
  });
});

describe('processInstanceTaskPath', () => {
  it('encodes the guid and scopes the tenant', () => {
    expect(processInstanceTaskPath(7, 'a/b', 't1')).toBe(
      '/m8flow/process-instances/7/tasks/a%2Fb?tenantId=t1',
    );
  });
});

describe('processInstanceEventsPath with filters', () => {
  it('sends only the filters that are set, in a stable order', () => {
    expect(
      processInstanceEventsPath(7, 't1', { eventType: 'task_failed', taskType: '', page: 2, perPage: 50 }),
    ).toBe('/m8flow/process-instances/7/events?tenantId=t1&event_type=task_failed&page=2&per_page=50');
  });
});

describe('fetchProcessInstanceEvents', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('fills pagination and filter options when an older payload omits them', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: true, json: async () => ({ results: [] }) }),
    );
    await expect(fetchProcessInstanceEvents(7)).resolves.toEqual({
      results: [],
      pagination: { count: 0, total: 0, pages: 0 },
      filter_options: { event_types: [], task_types: [] },
    });
  });
});
