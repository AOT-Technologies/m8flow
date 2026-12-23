// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import { buildPermissionCheckRequest, hasPermission } from './permissionCheckTargets';

describe('permission check targets', () => {
  it('groups operation targets into the request shape expected by permissions-check', () => {
    const request = buildPermissionCheckRequest();

    expect(request['/process-models']).toEqual(['GET', 'POST', 'PUT']);
    expect(request['/m8flow/templates/{id}']).toEqual(['PUT', 'DELETE']);
    expect(request['/m8flow/tenants/{id}/groups/{group}/members/{username}']).toEqual(['PUT', 'DELETE']);
    expect(request['/m8flow/task-review-access']).toEqual(['GET']);
    expect(request['/m8flow/task-review-access/{id}/submit']).toEqual(['POST']);
    expect(request['/m8flow/home-task-count']).toEqual(['GET']);
    expect(request['/process-instances']).toEqual(['GET', 'POST']);
    expect(request['/process-instances/for-me']).toEqual(['GET']);
    expect(request['/process-instances/{id}/task-runs/{task_run_id}/retry']).toEqual(['POST']);
    expect(request['/process-model-files/{id}']).toEqual(['GET']);
    expect(request['/m8flow/named-values']).toEqual(['GET', 'POST']);
    expect(request['/m8flow/named-values/{id}']).toEqual(['GET', 'PUT', 'DELETE']);
    expect(request).not.toHaveProperty('/tasks');
  });

  it('reads a named permission from the matching URI and method', () => {
    expect(hasPermission({ '/process-models': { PUT: true } }, 'updateProcessModels')).toBe(true);
    expect(hasPermission({ '/process-models': { POST: true } }, 'updateProcessModels')).toBe(false);
    expect(hasPermission({}, 'updateProcessModels')).toBe(false);
  });
});
