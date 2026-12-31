// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import type { Browser, Page } from '@playwright/test';

import { superAdminCredentials, type DesignerPersona } from './auth';
import {
  addTenantMember,
  assignTenantGroupMember,
  backendFetch,
  deleteKeycloakUser,
  ensureKeycloakUser,
  ensureTenantGroup,
  getTenantBySlug,
  removeTenantMember,
} from './backendApi';
import { SEED_TENANT_SLUG } from './fixtures';
import { withPage } from './processFlow';

/**
 * Users the task assignment tests create (and delete afterwards), all in tenant m8flow:
 *  - admin: tenant admin who is also in the task's group, so it may claim, assign and take over
 *  - a, b:  members of the task's group (Approvers lane), no admin rights
 *  - c:     a reviewer in another group: not a member of the task's group
 *  - long:  member of the task's group with a very long name
 * Password = user name.
 */
export const ASSIGN_USERS = {
  admin: { username: 'e2e-asg-admin', password: 'e2e-asg-admin', display: 'E2E Assign Admin' },
  a: { username: 'e2e-asg-a', password: 'e2e-asg-a', display: 'E2E Assign UserA' },
  b: { username: 'e2e-asg-b', password: 'e2e-asg-b', display: 'E2E Assign UserB' },
  c: { username: 'e2e-asg-c', password: 'e2e-asg-c', display: 'E2E Assign UserC' },
  /** Member of the task's group with a very long name (layout check). */
  long: { username: 'e2e-asg-long', password: 'e2e-asg-long', display: 'E2E Assign Bartholomew-Maximilian Featherstonehaugh-Worthington' },
} satisfies Record<string, DesignerPersona & { display: string }>;

/** The lane of the task the tests use (flow-single-approval template). */
export const TASK_GROUP = 'Approvers';
const ADMIN_GROUP = 'Administrators';
const OUTSIDERS = { name: 'E2E Assign Outsiders', roles: ['reviewer'] };

const asSuperAdmin = <T>(browser: Browser, fn: (p: Page) => Promise<T>) => withPage(browser, superAdminCredentials(), fn, 'platformAdmin');

const seedUser = (u: (typeof ASSIGN_USERS)[keyof typeof ASSIGN_USERS]) => ({
  username: u.username,
  password: u.password,
  email: `${u.username}@baseline.example.test`,
  firstName: u.display.split(' ').slice(0, 2).join(' '),
  lastName: u.display.split(' ').slice(2).join(' '),
});

/** Creates the users and puts them in their groups (safe to repeat). */
export async function ensureAssignmentUsers(browser: Browser): Promise<void> {
  await asSuperAdmin(browser, async (sa) => {
    const tenant = (await getTenantBySlug(sa, SEED_TENANT_SLUG)).id;
    for (const u of Object.values(ASSIGN_USERS)) await ensureKeycloakUser(sa, seedUser(u));
    const place = async (username: string, groups: string[]) => {
      await addTenantMember(sa, tenant, username, groups);
      for (const g of groups) await assignTenantGroupMember(sa, tenant, g, username);
    };
    await ensureTenantGroup(sa, tenant, OUTSIDERS.name, OUTSIDERS.roles);
    await place(ASSIGN_USERS.admin.username, [ADMIN_GROUP, TASK_GROUP]);
    await place(ASSIGN_USERS.a.username, [TASK_GROUP]);
    await place(ASSIGN_USERS.b.username, [TASK_GROUP]);
    await place(ASSIGN_USERS.c.username, [OUTSIDERS.name]);
    await place(ASSIGN_USERS.long.username, [TASK_GROUP]);
  });
}

/** Puts the user in the task's group, or takes them out of it (used to check a removed owner). */
export async function setTaskGroupMember(browser: Browser, username: string, member: boolean): Promise<void> {
  await asSuperAdmin(browser, async (sa) => {
    const tenant = (await getTenantBySlug(sa, SEED_TENANT_SLUG)).id;
    if (member) {
      await assignTenantGroupMember(sa, tenant, TASK_GROUP, username);
      return;
    }
    const path = `/v1.0/m8flow/tenants/${encodeURIComponent(tenant)}/groups/${encodeURIComponent(TASK_GROUP)}/members/${encodeURIComponent(username)}`;
    const result = await backendFetch(sa, path, { method: 'DELETE' });
    if (result.status >= 300 && result.status !== 404) throw new Error(`removing ${username} from ${TASK_GROUP} failed: ${result.status}`);
  });
}

/** Removes the users and the group made for them. Best effort. */
export async function removeAssignmentUsers(browser: Browser): Promise<void> {
  await asSuperAdmin(browser, async (sa) => {
    const tenant = (await getTenantBySlug(sa, SEED_TENANT_SLUG)).id;
    for (const u of Object.values(ASSIGN_USERS)) {
      await removeTenantMember(sa, tenant, u.username).catch(() => false);
      await deleteKeycloakUser(sa, u.username).catch(() => false);
    }
    await backendFetch(sa, `/v1.0/m8flow/tenants/${encodeURIComponent(tenant)}/groups/${encodeURIComponent(OUTSIDERS.name)}`, { method: 'DELETE' }).catch(() => null);
  });
}
