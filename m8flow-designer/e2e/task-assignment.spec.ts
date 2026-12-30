// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';

import { signInAsSharedRealmUser, tenantAdminCredentials, viewerCredentials } from './helpers/auth';
import { PARITY_SECOND_TENANT_SLUG } from './helpers/fixtures';
import { ASSIGN_USERS, TASK_GROUP, ensureAssignmentUsers, removeAssignmentUsers, setTaskGroupMember } from './helpers/assignmentUsers';
import { closeRolePages, instanceAction, rolePage, startInstance, useFlowCatalog, waitForStatus, waitForTask, withPage, type FlowModel } from './helpers/processFlow';
import { logResult } from './helpers/processesPage';

/**
 * M8F-823: task assignment on the Task details page (Claim / Assign / Reassign / Take over / Release).

 * Users (made here, removed afterwards; see helpers/assignmentUsers.ts):
 *   Admin  – tenant admin, also in the task's group
 *   User A, User B – members of the task's group
 *   User C – reviewer outside the task's group
 * Each test starts its own process instance (a fresh copy of a one-approval model whose task waits
 * for the Approvers group), so the tests do not depend on each other.
 */

const flow = useFlowCatalog(test, 'assign', {
  approval: { name: 'Assign', template: 'flow-single-approval' },
  sequence: { name: 'Assign Sequence', template: 'flow-assign-sequence' },
  parallel: { name: 'Assign Parallel', template: 'flow-assign-parallel' },
  named: { name: 'Assign Named', template: 'flow-assign-named' },
});
const { admin: ADMIN, a: A, b: B, c: C, long: LONG } = ASSIGN_USERS;
type U = (typeof ASSIGN_USERS)[keyof typeof ASSIGN_USERS];
const FIELD = 'Approval note';

// No click or page load may wait for ever.
test.use({ actionTimeout: 20_000, navigationTimeout: 60_000 });

/** "With <name>": the app shows the display name, or the user name when there is none. */
const withUser = (u: U) => new RegExp(`^With (${u.display}|${u.username})`);

async function as(browser: Browser, u: U): Promise<Page> {
  return rolePage(browser, u);
}

/** A new task waiting in the group queue: returns its id. */
async function newTask(browser: Browser): Promise<{ id: number; model: FlowModel; instance: number }> {
  const model = await flow.fresh(browser, 'approval');
  const instance = await withPage(browser, tenantAdminCredentials(), (p) => startInstance(p, flow, model.route));
  const task = await waitForTask(await as(browser, A), instance);
  return { id: task.id, model, instance };
}

/** Starts the catalog model `key` (one instance per call; these models are not changed by the tests). */
async function startModel(browser: Browser, key: 'sequence' | 'parallel' | 'named'): Promise<number> {
  return withPage(browser, tenantAdminCredentials(), (p) => startInstance(p, flow, flow.model(key).route));
}

/** User A claims the task through the page. */
async function claimAsA(browser: Browser, id: number): Promise<Page> {
  const a = await as(browser, A);
  await openTask(a, id);
  await button(a, 'Claim').click();
  await expect(status(a)).toContainText('With me');
  return a;
}

/** The seeded tenant admin: an admin who is NOT in the task's group. */
const outsideAdmin = (browser: Browser) => rolePage(browser, tenantAdminCredentials());

async function openTask(page: Page, id: number): Promise<void> {
  await page.goto(`/task-review/${id}`);
  await expect(card(page, 'Assignment')).toBeVisible();
}

const card = (page: Page, title: string): Locator => page.getByRole('heading', { name: title, exact: true }).locator('xpath=../..');
const status = (page: Page) => page.getByTestId('task-assignment-status');
const button = (page: Page, name: string) => card(page, 'Assignment').getByRole('button', { name, exact: true });
const ACTIONS = ['Claim', 'Assign…', 'Reassign…', 'Take over', 'Release'];

/** The assignment buttons the page shows, in the order of ACTIONS. */
async function actions(page: Page): Promise<string[]> {
  const shown: string[] = [];
  for (const name of ACTIONS) if (await button(page, name).isVisible()) shown.push(name);
  return shown;
}

async function expectActions(page: Page, who: string, want: string[]): Promise<void> {
  await expect.poll(() => actions(page), { message: `${who}: assignment buttons` }).toEqual(want);
}

async function expectFormLocked(page: Page, locked: boolean, who: string): Promise<void> {
  const field = page.getByLabel(FIELD);
  if (locked) await expect(field, `${who}: form read-only`).toBeDisabled();
  else await expect(field, `${who}: form editable`).toBeEnabled();
}

async function expectBadge(page: Page, text: 'Awaiting your review' | 'In review'): Promise<void> {
  await expect(page.locator('main').getByText(text, { exact: true }).first()).toBeVisible();
}

/** Opens Assign… / Reassign…, picks the user and confirms. */
async function assignTo(page: Page, u: U, comment = ''): Promise<void> {
  const open = (await button(page, 'Reassign…').isVisible()) ? 'Reassign…' : 'Assign…';
  await button(page, open).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const group = dialog.getByLabel('Reviewer group');
  if (await group.isVisible().catch(() => false)) await group.selectOption({ label: TASK_GROUP }).catch(() => undefined);
  await dialog.getByLabel('Search users').fill(u.username);
  await dialog.getByRole('radio', { name: new RegExp(u.username) }).check();
  if (comment) await dialog.getByLabel('Optional comment').fill(comment);
  await dialog.getByRole('button', { name: open === 'Assign…' ? 'Assign' : 'Reassign', exact: true }).click();
  await expect(dialog).toBeHidden();
  // Wait until the card shows the new owner before the next action.
  await expect(status(page)).toContainText(new RegExp(`With (me|${u.display}|${u.username})`));
}

/**
 * Opens Task Review and picks the assignment filter in its dropdown. (Task Review remembers the
 * last filter used, so opening the page alone may still show "Assigned to me".)
 */
async function openList(page: Page, filter: 'mine' | 'unassigned' | 'all'): Promise<void> {
  await page.goto('/task-review');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  const select = page.getByLabel('Task assignment');
  if ((await select.inputValue()) !== filter) await select.selectOption(filter);
  await expect(select).toHaveValue(filter);
}

/** Task Review list rows, and the row of this model's task. */
const taskRows = (page: Page): Locator => page.locator('[data-slot="data-table-row"]');
const taskRow = (page: Page, model: FlowModel): Locator => taskRows(page).filter({ hasText: model.name }).first();

/**
 * True when Task Review, with the given assignment filter, lists this task (by its model name).
 * Waits until the list has loaded (a row of this model, or the empty message) and attaches a
 * screenshot of the list to the report, so a "not listed" result can be checked by eye.
 */
async function listed(page: Page, model: FlowModel, filter: 'mine' | 'unassigned' | 'all'): Promise<boolean> {
  await openList(page, filter);
  // The list has loaded when it shows a task row or the empty message.
  const row = taskRow(page, model);
  const empty = page.getByText('No pending tasks.', { exact: true });
  await expect(taskRows(page).first().or(empty).first()).toBeVisible({ timeout: 20_000 });
  const found = await row.isVisible({ timeout: 5_000 }).catch(() => false);
  await test.info().attach(`Task Review (${filter}) as ${await page.evaluate(() => document.title)} – ${found ? 'listed' : 'not listed'}`, {
    body: await page.screenshot({ fullPage: true }),
    contentType: 'image/png',
  });
  return found;
}

test.describe('Task assignment', { tag: ['@task-assignment'] }, () => {
  test.describe.configure({ timeout: 240_000 });

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000);
    await ensureAssignmentUsers(browser);
    // Every user signs in once, so the app knows their groups before tasks are created.
    for (const u of [ADMIN, A, B, C, LONG]) await as(browser, u);
  });

  test.afterAll(async ({ browser }) => {
    test.setTimeout(120_000);
    await closeRolePages();
    await removeAssignmentUsers(browser);
  });

  test('ASG-01: Unclaimed task – buttons by role, read-only form, badge and approval chain', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await expect(status(admin)).toContainText('Unassigned');
    await expectActions(admin, 'Admin', ['Claim', 'Assign…']);
    await expectFormLocked(admin, true, 'Admin before claiming');

    const a = await as(browser, A);
    await openTask(a, id);
    await expect(status(a)).toContainText('Unassigned');
    await expectActions(a, 'User A', ['Claim']);
    await expectFormLocked(a, true, 'User A before claiming');
    await expectBadge(a, 'Awaiting your review');
    await expect(card(a, 'Approval chain')).toContainText(TASK_GROUP);
    logResult('ASG-01', {
      scenario: 'Unclaimed task in the group queue',
      actions: ['Admin opens the task', 'User A opens the task'],
      expected: 'Admin: Claim + Assign…; member: Claim only; form read-only; "Awaiting your review"; chain shows the group',
      actual: 'as expected',
    });
  });

  test('ASG-02: Member claims – owner can work; others see "With <name>"', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await expect(status(a)).toContainText('Since');
    await expectActions(a, 'User A (owner)', ['Release']);
    await expectFormLocked(a, false, 'User A (owner)');
    await expectBadge(a, 'In review');
    await expect(card(a, 'Approval chain')).toContainText(new RegExp(`${A.display}|${A.username}`));

    const b = await as(browser, B);
    await openTask(b, id);
    await expect(status(b)).toContainText(withUser(A));
    await expect(status(b)).toContainText('Since');
    await expectActions(b, 'User B', []);
    await expectFormLocked(b, true, 'User B');

    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await expect(status(admin)).toContainText(withUser(A));
    await expectActions(admin, 'Admin', ['Reassign…', 'Take over']);

    // Refresh keeps the state.
    await a.reload();
    await expect(status(a)).toContainText('With me');
    await expectActions(a, 'User A after refresh', ['Release']);
  });

  test('ASG-03: Release returns the task to the group queue for everyone', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await a.getByLabel(FIELD).fill('E2E typed before release');
    await button(a, 'Release').click();
    await expect(status(a)).toContainText('Unassigned');
    await expectActions(a, 'User A after release', ['Claim']);
    await expectFormLocked(a, true, 'User A after release');
    await expectBadge(a, 'Awaiting your review');

    const b = await as(browser, B);
    await openTask(b, id);
    await expectActions(b, 'User B after release', ['Claim']);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await expectActions(admin, 'Admin after release', ['Claim', 'Assign…']);
  });

  test('ASG-04: Assign window – Assign disabled until a user is chosen, no-result search, Cancel', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Assign…').click();
    const dialog = admin.getByRole('dialog');
    await expect(dialog.getByRole('heading', { name: 'Assign task' })).toBeVisible();
    const submit = dialog.getByRole('button', { name: 'Assign', exact: true });
    await expect(submit, 'Assign disabled with no user chosen').toBeDisabled();
    await dialog.getByLabel('Search users').fill('zz-no-such-user');
    await expect(dialog.getByText('No matching users')).toBeVisible();
    await expect(submit).toBeDisabled();
    await dialog.getByLabel('Search users').fill(A.username);
    await dialog.getByRole('radio', { name: new RegExp(A.username) }).check();
    await expect(submit, 'Assign enabled once a user is chosen').toBeEnabled();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(status(admin), 'Cancel changes nothing').toContainText('Unassigned');
  });

  test('ASG-05: Admin assigns with a comment – assignee finds it under "Assigned to me"', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await assignTo(admin, A, 'E2E: please review');
    await expect(status(admin)).toContainText(withUser(A));
    await expectActions(admin, 'Admin after assign', ['Reassign…', 'Take over']);

    const a = await as(browser, A);
    expect(await listed(a, model, 'mine'), 'User A: listed under Assigned to me').toBe(true);
    await openTask(a, id);
    await expect(status(a)).toContainText('With me');
    await expectFormLocked(a, false, 'User A (assignee)');

    const b = await as(browser, B);
    await openTask(b, id);
    await expectActions(b, 'User B', []);
    await expectFormLocked(b, true, 'User B');
  });

  test('ASG-06: Reassign from User A to User B – A loses edit access', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');

    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await assignTo(admin, B);
    await expect(status(admin)).toContainText(withUser(B));

    await openTask(a, id);
    await expect(status(a)).toContainText(withUser(B));
    await expectActions(a, 'User A after reassign', []);
    await expectFormLocked(a, true, 'User A after reassign');
    expect(await listed(a, model, 'mine'), 'User A: no longer under Assigned to me').toBe(false);

    const b = await as(browser, B);
    expect(await listed(b, model, 'mine'), 'User B: under Assigned to me').toBe(true);
    await openTask(b, id);
    await expect(status(b)).toContainText('With me');
    await expectFormLocked(b, false, 'User B (new owner)');
  });

  test('ASG-07: Take over, release, then assign again', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');

    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Take over').click();
    await expect(status(admin)).toContainText('With me');
    await expectActions(admin, 'Admin after take over', ['Release']);
    await expectFormLocked(admin, false, 'Admin after take over');

    await openTask(a, id);
    await expect(status(a)).toContainText(withUser(ADMIN));
    await expectActions(a, 'User A after take over', []);
    await expectFormLocked(a, true, 'User A after take over');

    await openTask(admin, id);
    await button(admin, 'Release').click();
    await expect(status(admin)).toContainText('Unassigned');
    await expectActions(admin, 'Admin after release', ['Claim', 'Assign…']);
    await assignTo(admin, B);
    await expect(status(admin)).toContainText(withUser(B));
  });

  test('ASG-08: Only the owner submits; a completed task has no assignment actions', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');

    const b = await as(browser, B);
    await openTask(b, id);
    // The Submit button is shown to everyone but only the owner can use it.
    await expect(b.getByRole('button', { name: 'Submit', exact: true }), 'User B: Submit disabled').toBeDisabled();

    await openTask(a, id);
    await a.getByLabel(FIELD).fill('E2E approved');
    await a.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(a).toHaveURL(/\/task-review(\?|$)/);

    for (const [u, who] of [[A, 'User A'], [B, 'User B'], [ADMIN, 'Admin']] as const) {
      const p = await as(browser, u);
      await p.goto(`/task-review/${id}`);
      await expect(p.getByRole('heading', { level: 1 })).toBeVisible();
      await expectActions(p, `${who} on the completed task`, []);
    }
  });

  test('ASG-09: Claim on an out-of-date page after someone else claimed', async ({ browser }) => {
    const { id } = await newTask(browser);
    const b = await as(browser, B);
    await openTask(b, id); // User B's page now shows Claim
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');

    await button(b, 'Claim').click(); // stale page
    await expect(card(b, 'Assignment').getByRole('alert').or(status(b).filter({ hasText: withUser(A) }))).toBeVisible();
    await b.reload();
    await expect(status(b)).toContainText(withUser(A));
    await openTask(a, id);
    await expect(status(a), 'User A still owns the task').toContainText('With me');
  });

  test('ASG-10: Release on an out-of-date page after the admin reassigned', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');

    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await assignTo(admin, B);

    await button(a, 'Release').click(); // stale page
    await expect(card(a, 'Assignment').getByRole('alert').or(status(a).filter({ hasText: withUser(B) }))).toBeVisible();
    await openTask(admin, id);
    await expect(status(admin), 'the task stays with User B').toContainText(withUser(B));
  });

  test('ASG-11: Opening the task by link as a non-member – the task is not shown', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const c = await as(browser, C);
    await c.goto(`/task-review/${id}`);
    await expect(c.locator('main, h1').first()).toBeVisible();
    await c.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    await expect(c.getByRole('heading', { name: 'Assignment', exact: true }), 'User C does not see the task').toHaveCount(0);
    await expect(c.getByText(model.name)).toHaveCount(0);
    expect(await listed(c, model, 'all'), 'not in User C\'s Task Review').toBe(false);
  });

  test('ASG-12: Task Review lists follow claim and release', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const a = await as(browser, A);
    expect(await listed(a, model, 'unassigned'), 'unclaimed: under Unassigned').toBe(true);
    expect(await listed(a, model, 'mine'), 'unclaimed: not under Assigned to me').toBe(false);
    await openTask(a, id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    expect(await listed(a, model, 'mine'), 'claimed: under Assigned to me').toBe(true);
    expect(await listed(a, model, 'unassigned'), 'claimed: not under Unassigned').toBe(false);
    const b = await as(browser, B);
    expect(await listed(b, model, 'all'), 'claimed: still listed for User B').toBe(true);
    await expect(taskRow(b, model), 'User B sees who has it').toContainText(new RegExp(`With (${A.display}|${A.username})`));
    await expect(taskRow(b, model), 'status CLAIMED').toContainText(/claimed/i);
    await openTask(a, id);
    await button(a, 'Release').click();
    await expect(status(a)).toContainText('Unassigned');
    expect(await listed(a, model, 'mine'), 'released: not under Assigned to me').toBe(false);
    expect(await listed(a, model, 'unassigned'), 'released: back under Unassigned').toBe(true);
  });


  test('ASG-13: Admin outside the task group – Assign…/Reassign… only, no Claim or Take over', async ({ browser }) => {
    const { id } = await newTask(browser);
    const adm = await outsideAdmin(browser);
    await openTask(adm, id);
    await expectActions(adm, 'Admin outside the group, unclaimed', ['Assign…']);
    await claimAsA(browser, id);
    await openTask(adm, id);
    await expect(status(adm)).toContainText(withUser(A));
    await expectActions(adm, 'Admin outside the group, claimed by User A', ['Reassign…']);
  });

  test('ASG-14: Viewer opens the task by link – the task is not shown', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const v = await rolePage(browser, viewerCredentials());
    await v.goto(`/task-review/${id}`);
    await expect(v.locator('main, h1').first()).toBeVisible();
    await v.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    await expect(v.getByRole('heading', { name: 'Assignment', exact: true }), 'the Viewer does not see the task').toHaveCount(0);
    await expect(v.getByText(model.name)).toHaveCount(0);
  });

  test('ASG-15: Two members claim at the same moment – only one gets the task', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    const b = await as(browser, B);
    await openTask(a, id);
    await openTask(b, id);
    await Promise.all([button(a, 'Claim').click(), button(b, 'Claim').click()]);
    await a.reload();
    await b.reload();
    await expect(status(a)).not.toContainText('Unassigned');
    const aOwns = (await status(a).innerText()).includes('With me');
    const bOwns = (await status(b).innerText()).includes('With me');
    expect([aOwns, bOwns].filter(Boolean), 'exactly one owner').toHaveLength(1);
    const loser = aOwns ? b : a;
    await expect(status(loser)).toContainText(withUser(aOwns ? A : B));
    await expectActions(loser, 'the user who lost the race', []);
  });

  test('ASG-16: Submit on an out-of-date page after the admin took over', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await a.getByLabel(FIELD).fill('E2E late submit');
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Take over').click();
    await expect(status(admin)).toContainText('With me');

    await a.getByRole('button', { name: 'Submit', exact: true }).click(); // stale page
    await expect(a.getByRole('alert').first(), 'User A gets a message').toBeVisible();
    await openTask(admin, id);
    await expect(status(admin), 'the task is still open and with the admin').toContainText('With me');
  });

  test('ASG-17: Late Assign replaces the new owner; late Take over after a release is refused', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    // Assign window open while User A claims: assigning to User B then replaces User A.
    await openTask(admin, id);
    await button(admin, 'Assign…').click();
    await expect(admin.getByRole('dialog')).toBeVisible();
    await claimAsA(browser, id);
    const dialog = admin.getByRole('dialog');
    await dialog.getByLabel('Search users').fill(B.username);
    await dialog.getByRole('radio', { name: new RegExp(B.username) }).check();
    await dialog.getByRole('button', { name: 'Assign', exact: true }).click();
    // Let the assign finish before reloading (a reload would cancel it).
    await expect(dialog.or(admin.getByRole('alert')).first()).toBeHidden({ timeout: 20_000 }).catch(() => undefined);
    await expect(status(admin)).not.toContainText('Unassigned');
    await admin.reload();
    await expect(status(admin), 'late Assign gives the task to User B').toContainText(withUser(B));

    // Page shows Take over, the owner (User B) releases, then the admin clicks Take over: refused.
    await openTask(admin, id);
    await expect(button(admin, 'Take over')).toBeVisible();
    const b = await as(browser, B);
    await openTask(b, id);
    await button(b, 'Release').click();
    await expect(status(b)).toContainText('Unassigned');
    await button(admin, 'Take over').click(); // stale page
    // The message is shown at the top of the page, not inside the Assignment card.
    await expect(admin.getByRole('alert').first(), 'late Take over is refused with a message').toBeVisible();
    await admin.reload();
    await expect(status(admin), 'the task stays in the group queue').toContainText('Unassigned');
  });

  test('ASG-18: Another tenant\'s user opens the task link – no task data', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const ctx = await browser.newContext();
    const other = await ctx.newPage();
    try {
      await signInAsSharedRealmUser(other, { username: 'e2e-t2-reviewer', password: process.env.M8FLOW_E2E_TENANT2_PASSWORD ?? 'e2e-t2-reviewer' }, PARITY_SECOND_TENANT_SLUG);
      await other.goto(`/task-review/${id}`);
      await expect(other.locator('main, h1').first()).toBeVisible();
      await other.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
      await expect(other.getByText(model.name), 'the other tenant sees nothing of the task').toHaveCount(0);
      await expect(other.getByRole('heading', { name: 'Assignment', exact: true })).toHaveCount(0);
    } finally {
      await ctx.close();
    }
  });

  test('ASG-19: Assign window – search by name and by user name, one choice only, assign without comment', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Assign…').click();
    const dialog = admin.getByRole('dialog');
    const search = dialog.getByLabel('Search users');
    await search.fill(A.display.split(' ').pop()!);
    await expect(dialog.getByRole('radio', { name: new RegExp(A.username) })).toBeVisible();
    await expect(dialog.getByRole('radio', { name: new RegExp(B.username) })).toHaveCount(0);
    await search.fill(B.username.toUpperCase());
    await expect(dialog.getByRole('radio', { name: new RegExp(B.username) }), 'search ignores case').toBeVisible();
    await search.fill('e2e-asg-');
    await expect(dialog.getByRole('radio', { name: new RegExp(A.username) })).toBeVisible();
    await expect(dialog.getByRole('radio', { name: new RegExp(C.username) }), 'non-member not offered').toHaveCount(0);
    await dialog.getByRole('radio', { name: new RegExp(A.username) }).check();
    await dialog.getByRole('radio', { name: new RegExp(B.username) }).check();
    await expect(dialog.getByRole('radio', { name: new RegExp(A.username) }), 'only one user selected').not.toBeChecked();
    await dialog.getByRole('button', { name: 'Assign', exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(status(admin)).toContainText(withUser(B));
  });

  test('ASG-20: Approval chain follows reassign and take over; Cancel on Reassign keeps the owner', async ({ browser }) => {
    const { id } = await newTask(browser);
    await claimAsA(browser, id);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Reassign…').click();
    await admin.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(status(admin), 'Cancel keeps User A').toContainText(withUser(A));
    await assignTo(admin, B);
    await expect(card(admin, 'Approval chain')).toContainText(new RegExp(`${B.display}|${B.username}`));
    await button(admin, 'Take over').click();
    await expect(status(admin)).toContainText('With me');
    await expect(card(admin, 'Approval chain')).toContainText(new RegExp(`${ADMIN.display}|${ADMIN.username}`));
  });

  test('ASG-21: Owner gets a message for a missing required field; admin takes over and submits', async ({ browser }) => {
    const { id, model, instance } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await a.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(a, 'stays on the task').toHaveURL(new RegExp(`/task-review/${id}`));
    await expect(status(a)).toContainText('With me');

    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Take over').click();
    await expect(status(admin)).toContainText('With me');
    expect(await listed(admin, model, 'mine'), 'taken-over task under the admin\'s Assigned to me').toBe(true);
    expect(await listed(a, model, 'mine'), 'gone from User A\'s Assigned to me').toBe(false);
    await openTask(admin, id);
    await admin.getByLabel(FIELD).fill('E2E approved by admin');
    await admin.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(admin).toHaveURL(/\/task-review(\?|$)/);
    await withPage(browser, tenantAdminCredentials(), (p) => waitForStatus(p, instance, 'complete'));
    expect(await listed(admin, model, 'all'), 'completed task leaves the list').toBe(false);
  });

  test('ASG-22: Process paused while the task is claimed – form locked, works again after resume', async ({ browser }) => {
    const { id, instance } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await withPage(browser, tenantAdminCredentials(), (p) => instanceAction(p, instance, 'suspend'));
    await openTask(a, id);
    await expectFormLocked(a, true, 'User A while paused');
    await expect(a.getByRole('button', { name: 'Submit', exact: true })).toBeDisabled();
    await withPage(browser, tenantAdminCredentials(), (p) => instanceAction(p, instance, 'resume'));
    await openTask(a, id);
    await expect(status(a)).toContainText('With me');
    await expectFormLocked(a, false, 'User A after resume');
  });

  test('ASG-23: Task history records claim, release, reassign and take over', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await button(a, 'Release').click();
    await expect(status(a)).toContainText('Unassigned');
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await assignTo(admin, A, 'E2E history comment');
    await assignTo(admin, B);
    await button(admin, 'Take over').click();
    await expect(status(admin)).toContainText('With me');
    await admin.reload();
    for (const event of ['claimed a task', 'released a task', 'reassigned a task', 'took over a task']) {
      await expect.soft(admin.getByText(event).first(), `history shows "${event}"`).toBeVisible();
    }
  });

  test('ASG-24: Refresh after release, browser Back after claiming', async ({ browser }) => {
    const { id, model } = await newTask(browser);
    const a = await as(browser, A);
    await openList(a, 'all');
    await taskRow(a, model).click();
    await expect(a).toHaveURL(new RegExp(`/task-review/${id}`));
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await a.goBack();
    await expect(a).toHaveURL(/\/task-review(\?|$)/);
    await a.goForward();
    await expect(status(a)).toContainText('With me');
    await button(a, 'Release').click();
    await a.reload();
    await expect(status(a)).toContainText('Unassigned');
    await expectActions(a, 'User A after release and refresh', ['Claim']);
  });

  test('ASG-25: Typed changes are not kept when the owner leaves the page', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await a.getByLabel(FIELD).fill('E2E not saved');
    await a.goto('/task-review');
    await openTask(a, id);
    await expect(status(a), 'the task stays with User A').toContainText('With me');
    await expect(a.getByLabel(FIELD), 'typed value not kept').toHaveValue('');
  });

  test('ASG-26: Admin in the group claims the task himself', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Claim').click();
    await expect(status(admin)).toContainText('With me');
    await expectActions(admin, 'Admin after claiming', ['Release']);
    await expectFormLocked(admin, false, 'Admin after claiming');
    const a = await as(browser, A);
    await openTask(a, id);
    await expect(status(a)).toContainText(withUser(ADMIN));
    await expectActions(a, 'User A', []);
  });

  test('ASG-27: Badge for others while claimed; completed task – badge, chain and read-only form', async ({ browser }) => {
    const { id, instance } = await newTask(browser);
    const a = await claimAsA(browser, id);
    const b = await as(browser, B);
    await openTask(b, id);
    await expectBadge(b, 'In review');
    await expect(b.locator('main').getByText('Awaiting your review', { exact: true }), 'not "Awaiting your review" for User B').toHaveCount(0);

    await openTask(a, id);
    await a.getByLabel(FIELD).fill('E2E approved');
    await a.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(a).toHaveURL(/\/task-review(\?|$)/);
    await withPage(browser, tenantAdminCredentials(), (p) => waitForStatus(p, instance, 'complete'));

    for (const [u, who] of [[A, 'User A'], [ADMIN, 'Admin']] as const) {
      const p = await as(browser, u);
      await p.goto(`/task-review/${id}`);
      await expect(p.locator('main').getByText('Completed', { exact: true }).first(), `${who}: badge Completed`).toBeVisible();
      await expect(card(p, 'Approval chain'), `${who}: chain shows who completed it`).toContainText(new RegExp(`${A.display}|${A.username}`));
      await expect(card(p, 'Approval chain'), `${who}: chain shows the step as completed`).toContainText(/Completed/);
      await expectActions(p, `${who} on the completed task`, []);
      if (await p.getByLabel(FIELD).count()) await expectFormLocked(p, true, `${who} on the completed task`);
    }
  });

  test('ASG-28: Long user name fits the Assignment card and the approval chain', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await assignTo(admin, LONG);
    for (const title of ['Assignment', 'Approval chain']) {
      const box = card(admin, title);
      await expect(box).toContainText(/Featherstonehaugh|e2e-asg-long/);
      const overflow = await box.evaluate((el) => el.scrollWidth - el.clientWidth);
      expect(overflow, `${title}: nothing sticks out of the card`).toBeLessThanOrEqual(1);
    }
    for (const name of ['Reassign…', 'Take over']) {
      const b = await button(admin, name).boundingBox();
      const c = await card(admin, 'Assignment').boundingBox();
      expect(b && c && b.x >= c.x && b.x + b.width <= c.x + c.width + 1, `${name} stays inside the card`).toBe(true);
    }
  });

  test('ASG-30: Process ended while the task is claimed – no actions, read-only', async ({ browser }) => {
    const { id, instance } = await newTask(browser);
    const a = await claimAsA(browser, id);
    await withPage(browser, tenantAdminCredentials(), (p) => instanceAction(p, instance, 'terminate'));
    await withPage(browser, tenantAdminCredentials(), (p) => waitForStatus(p, instance, 'terminated'));
    await a.goto(`/task-review/${id}`);
    await expect(a.locator('main, h1').first()).toBeVisible();
    await expectActions(a, 'User A after the process ended', []);
    if (await a.getByLabel(FIELD).count()) await expectFormLocked(a, true, 'User A after the process ended');
    const submit = a.getByRole('button', { name: 'Submit', exact: true });
    if (await submit.count()) await expect(submit, 'Submit disabled').toBeDisabled();
  });

  test('ASG-31: Owner removed from the group while holding the task – admin can still take over', async ({ browser }) => {
    const { id } = await newTask(browser);
    await claimAsA(browser, id);
    await setTaskGroupMember(browser, A.username, false);
    try {
      const admin = await as(browser, ADMIN);
      await openTask(admin, id);
      await expect(status(admin)).toContainText(withUser(A));
      await expectActions(admin, 'Admin, owner no longer in the group', ['Reassign…', 'Take over']);
      const a = await as(browser, A);
      await a.goto(`/task-review/${id}`);
      await expect(a.locator('main, h1').first()).toBeVisible();
      const submit = a.getByRole('button', { name: 'Submit', exact: true });
      const canSubmit = (await submit.count()) > 0 && (await submit.isEnabled());
      test.info().annotations.push({ type: 'result', description: `removed owner: Submit ${canSubmit ? 'still enabled' : 'not available'}` });
      await button(admin, 'Take over').click();
      await expect(status(admin)).toContainText('With me');
    } finally {
      await setTaskGroupMember(browser, A.username, true);
    }
  });

  test('ASG-32: Two tasks for the same group at once – claiming one leaves the other unclaimed', async ({ browser }) => {
    const instance = await startModel(browser, 'parallel');
    const a = await as(browser, A);
    const one = await waitForTask(a, instance, 'E2E Review Part One');
    const two = await waitForTask(a, instance, 'E2E Review Part Two');
    await openTask(a, one.id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await openTask(a, two.id);
    await expect(status(a), 'the other task is still unclaimed').toContainText('Unassigned');
    await expectActions(a, 'User A on the other task', ['Claim']);
    const b = await as(browser, B);
    await openTask(b, two.id);
    await expectActions(b, 'User B on the other task', ['Claim']);
  });

  test('ASG-33: The next task for the same group starts unassigned after a submit', async ({ browser }) => {
    const instance = await startModel(browser, 'sequence');
    const a = await as(browser, A);
    const first = await waitForTask(a, instance, 'E2E First Review');
    await openTask(a, first.id);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await a.getByLabel(FIELD).fill('E2E first done');
    await a.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(a).toHaveURL(/\/task-review(\?|$)/);
    const second = await waitForTask(a, instance, 'E2E Second Review');
    await openTask(a, second.id);
    await expect(status(a), 'not kept with User A').toContainText('Unassigned');
    await expectActions(a, 'User A on the next task', ['Claim']);
    const b = await as(browser, B);
    await openTask(b, second.id);
    await expectActions(b, 'User B on the next task', ['Claim']);
  });

  test('ASG-34: Task for one named user – only that user can work on it; no Assign/Take over', async ({ browser }) => {
    const instance = await startModel(browser, 'named');
    const a = await as(browser, A);
    const task = await waitForTask(a, instance);
    await openTask(a, task.id);
    await expectActions(a, 'User A (named)', ['Claim']);
    await button(a, 'Claim').click();
    await expect(status(a)).toContainText('With me');
    await expectFormLocked(a, false, 'User A (named)');

    const b = await as(browser, B);
    await b.goto(`/task-review/${task.id}`);
    await expect(b.locator('main, h1').first()).toBeVisible();
    await b.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    if (await b.getByRole('heading', { name: 'Assignment', exact: true }).isVisible().catch(() => false)) {
      await expectActions(b, 'User B (not named)', []);
    }
    const admin = await as(browser, ADMIN);
    await admin.goto(`/task-review/${task.id}`);
    await expect(admin.locator('main, h1').first()).toBeVisible();
    await admin.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    if (await admin.getByRole('heading', { name: 'Assignment', exact: true }).isVisible().catch(() => false)) {
      // Take over and Claim are for the named user's lane only. Whether Reassign… should be offered on
      // a named-user task is not decided yet: the test records it.
      const shown = await actions(admin);
      expect(shown, 'no Claim or Take over for the admin on a named-user task').not.toContain('Take over');
      expect(shown).not.toContain('Claim');
      test.info().annotations.push({ type: 'result', description: `admin on a named-user task sees: ${shown.join(', ') || 'no buttons'}` });
    }
  });

  test('ASG-35: Double-click on Claim claims once, without an error', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    await openTask(a, id);
    await button(a, 'Claim').dblclick();
    await expect(status(a)).toContainText('With me');
    await expect(card(a, 'Assignment').getByRole('alert')).toHaveCount(0);
    await a.reload();
    await expect(status(a)).toContainText('With me');
  });

  test('ASG-36: Assign window – Escape and the close button close it without changes', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    const dialog = admin.getByRole('dialog');
    await button(admin, 'Assign…').click();
    await expect(dialog).toBeVisible();
    await admin.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
    await button(admin, 'Assign…').click();
    await expect(dialog).toBeVisible();
    const close = dialog.getByRole('button', { name: 'Close', exact: true });
    if (await close.count()) {
      await close.click();
      await expect(dialog).toBeHidden();
    } else {
      await admin.keyboard.press('Escape');
    }
    await expect(status(admin), 'nothing changed').toContainText('Unassigned');
    await expect(button(admin, 'Assign…'), 'focus back on the page').toBeVisible();
  });

  test('ASG-37: Assign window – spaces only, special characters, a long comment, and no self-assign', async ({ browser }) => {
    const { id } = await newTask(browser);
    const admin = await as(browser, ADMIN);
    await openTask(admin, id);
    await button(admin, 'Assign…').click();
    const dialog = admin.getByRole('dialog');
    const search = dialog.getByLabel('Search users');
    await search.fill('   ');
    await expect(dialog.getByRole('radio').first(), 'spaces only: the list is shown').toBeVisible();
    await search.fill('%_*<>');
    await expect(dialog.getByText('No matching users'), 'special characters: a clear empty result').toBeVisible();
    await search.fill(ADMIN.username);
    await expect(dialog.getByRole('radio', { name: new RegExp(ADMIN.username) }), 'the admin is not offered himself (use Claim)').toHaveCount(0);
    await search.fill(A.username);
    await dialog.getByRole('radio', { name: new RegExp(A.username) }).check();
    await dialog.getByLabel('Optional comment').fill('E2E long comment. '.repeat(56));
    await dialog.getByRole('button', { name: 'Assign', exact: true }).click();
    await expect(dialog.getByRole('alert').or(status(admin).filter({ hasText: withUser(A) })).first(), 'assigned, or a clear message').toBeVisible();
    if (await dialog.isVisible()) test.info().annotations.push({ type: 'result', description: `long comment: "${await dialog.getByRole('alert').innerText()}"` });
  });

  test('ASG-38: Same user in two tabs – the second tab shows the task is already theirs', async ({ browser }) => {
    const { id } = await newTask(browser);
    const a = await as(browser, A);
    // A second "tab" with the same signed-in session (the test pages each have their own window).
    const ctx2 = await browser.newContext({ storageState: await a.context().storageState() });
    const tab2 = await ctx2.newPage();
    try {
      await openTask(a, id);
      await openTask(tab2, id);
      await button(a, 'Claim').click();
      await expect(status(a)).toContainText('With me');
      await button(tab2, 'Claim').click();
      await tab2.reload();
      await expect(status(tab2)).toContainText('With me');
      await expectActions(tab2, 'User A, second tab', ['Release']);
    } finally {
      await ctx2.close();
    }
  });

  test('ASG-39: Link to a task that does not exist – a clear page, no Assignment card', async ({ browser }) => {
    const a = await as(browser, A);
    await a.goto('/task-review/999999999');
    await expect(a.locator('main, h1').first()).toBeVisible();
    await a.waitForLoadState('networkidle', { timeout: 5_000 }).catch(() => undefined);
    await expect(a.getByRole('heading', { name: 'Assignment', exact: true })).toHaveCount(0);
    expect((await a.locator('main').innerText()).trim().length, 'the page says something').toBeGreaterThan(0);
  });

  test('ASG-40: Home "My tasks" lists the claimed task', async ({ browser }) => {
    const { id } = await newTask(browser);
    await claimAsA(browser, id);
    const a = await as(browser, A);
    await a.goto('/');
    await expect(a.getByRole('heading', { name: 'My tasks' })).toBeVisible();
    await expect(a.locator(`a[href="/task-review/${id}"]`).first(), 'the claimed task is on Home').toBeVisible();
  });
});
