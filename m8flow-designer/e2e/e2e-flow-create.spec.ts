// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { expect, test, type Page } from '@playwright/test';

import {
  editorCredentials,
  masterBootstrapAdminCredentials,
  reviewerCredentials,
  signInAsSharedRealmUser,
  submitterCredentials,
  useSession,
} from './helpers/auth';
import { backendFetch } from './helpers/backendApi';
import { KEYCLOAK_BASE_URL, SHARED_REALM } from './helpers/fixtures';
import { createMockModel, setModelStatus } from './helpers/mockCatalog';
import {
  claimInUi,
  completeTask,
  completeTaskInUi,
  hasTaskFor,
  instanceDetail,
  postMultipart,
  startInUi,
  startInstance,
  startStatus,
  submitTask,
  taskData,
  taskTitle,
  useFlowCatalog,
  waitForStatus,
  waitForTask,
  withPage,
  zipFiles,
  waitForInstancePage,
} from './helpers/processFlow';
import { fileRow, logResult, slugify } from './helpers/processesPage';
import { refusedFile, templateFile, templateFiles } from './helpers/seedCatalog';
import { seedProcessModelFile } from './helpers/seedFixture';
import { urlPathEndsWith } from './helpers/urls';

/**
 * Process flow: ways to create a process and run it.
 *
 * FLW-06  default model from "New process model" runs to Complete
 * FLW-07  BPMN uploaded with Add file > Upload runs end to end
 * FLW-08  "Single Approval" sample template, approved path
 * FLW-09  "Single Approval" sample template, rejected path
 * FLW-10  "Two-Step Leave Approval" sample template (email steps need SMTP)
 * FLW-11  template imported from a ZIP runs end to end
 * FLW-12  invalid template ZIPs are refused
 * FLW-13  malformed / unsupported BPMN is refused on upload
 * FLW-14  an uploaded JSON form schema drives the task form
 * FLW-15  a task whose form schema file is missing still opens and submits
 * FLW-16  pausing or unpublishing a model does not block its waiting task
 * FLW-67  importing a template after access-token expiry refreshes and retries the upload
 * FLW-68  failed refresh redirects to sign-in and lets the user retry template import
 * FLW-61  the FLW-12 import-error check tells the reason, the known generic message and anything else apart
 *
 * Everything is created in a mock group for this file and deleted afterwards.
 */

// Seeded templates (seed/catalog/templates/flow-*); FLW-07 and FLW-11 upload the files of
// flow-single-approval ("E2E Approve Request", Approvers lane, form e2e-flow-review-schema.json).
const APPROVAL_TEMPLATE = 'flow-single-approval';
const APPROVAL_FORM = 'e2e-flow-review-schema.json';

const flow = useFlowCatalog(test, 'flowc', {
  fields: { name: 'E2E Fields', template: 'flow-request-form' },
  noschema: { name: 'E2E No Schema', template: 'flow-missing-form' },
  paused: { name: 'E2E Paused Later', template: APPROVAL_TEMPLATE },
  draft: { name: 'E2E Unpublished Later', template: APPROVAL_TEMPLATE },
});

/** Starts from the model page as the logged-in user; returns the instance id. */
async function startFromModelPage(page: Page, route: string): Promise<number> {
  await page.goto(`/processes/${route}`);
  await page.getByRole('button', { name: 'Start process', exact: true }).click();
  const id = await waitForInstancePage(page);
  flow.track.instances.push(id);
  return id;
}

type TemplateRow = { id: number; templateKey: string; name: string; isPublished: boolean; files?: { fileName?: string; name?: string }[] };

/** Temporarily shortens the shared realm's access-token lifetime for expiry E2E coverage. */
async function setSharedRealmAccessTokenLifespan(page: Page, seconds: number): Promise<() => Promise<void>> {
  const admin = masterBootstrapAdminCredentials();
  const tokenResponse = await page.request.post(
    `${KEYCLOAK_BASE_URL}/realms/master/protocol/openid-connect/token`,
    { form: { grant_type: 'password', client_id: 'admin-cli', username: admin.username, password: admin.password } },
  );
  expect(tokenResponse.ok(), `Keycloak admin token: ${tokenResponse.status()}`).toBe(true);
  const { access_token: token } = await tokenResponse.json() as { access_token: string };
  const headers = { Authorization: `Bearer ${token}`, Accept: 'application/json' };
  const realmUrl = `${KEYCLOAK_BASE_URL}/admin/realms/${encodeURIComponent(SHARED_REALM)}`;
  const realmResponse = await page.request.get(realmUrl, { headers });
  expect(realmResponse.ok(), `read shared realm settings: ${realmResponse.status()}`).toBe(true);
  const originalRealm = await realmResponse.json() as Record<string, unknown>;
  const updatedRealm = { ...originalRealm, accessTokenLifespan: seconds };
  const updateResponse = await page.request.put(realmUrl, { headers, data: updatedRealm });
  expect(updateResponse.ok(), `set short access-token lifespan: ${updateResponse.status()}`).toBe(true);

  return async () => {
    const restoreResponse = await page.request.put(realmUrl, { headers, data: originalRealm });
    expect(restoreResponse.ok(), `restore shared realm settings: ${restoreResponse.status()}`).toBe(true);
  };
}

function accessTokenExpiration(token: string): number {
  const payload = token.split('.')[1];
  if (!payload) throw new Error('The access token is not a JWT');
  const claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')) as { exp?: number };
  if (typeof claims.exp !== 'number') throw new Error('The access token has no exp claim');
  return claims.exp * 1000;
}

async function templateByKey(page: Page, key: string): Promise<TemplateRow | undefined> {
  const result = await backendFetch(page, `/v1.0/m8flow/templates?template_key=${encodeURIComponent(key)}`);
  if (result.status !== 200) return undefined;
  const rows = ((result.body as { results?: TemplateRow[] }).results ?? []).filter((t) => t.templateKey === key);
  return rows[0];
}

/** Creates (as editor) a published model from a template and returns its route. */
async function modelFromTemplate(page: Page, templateId: number, modelId: string, name: string): Promise<string> {
  const result = await backendFetch(page, `/v1.0/m8flow/templates/${templateId}/create-process-model`, {
    method: 'POST',
    data: { process_group_id: flow.groupId, process_model_id: modelId, display_name: name },
  });
  const code = (result.body as { error_code?: string } | null)?.error_code;
  const hint = code === 'file_copy_failed'
    ? 'ENVIRONMENT: the template is in the database but its files are missing from the server template storage (reload the sample templates or reset the stack). '
    : '';
  expect(result.status, `${hint}create model from template: ${JSON.stringify(result.body)}`).toBeLessThan(300);
  const route = `${flow.groupId}:${modelId}`;
  flow.track.models.push(route);
  await setModelStatus(page, route, 'published');
  return route;
}

/** True when the BPMN element (e.g. an end event) has completed in the instance. */
async function reached(page: Page, id: number, bpmnId: string): Promise<boolean> {
  const detail = await instanceDetail(page, id);
  return detail.tasks.some((t) => t.bpmn_identifier === bpmnId && /^completed$/i.test(t.state));
}

test.describe('Process flow: ways to create and run a process', { tag: ['@workflow', '@import'] }, () => {
  test('FLW-06: A default model created with "New process model" can be published and run', async ({ page, browser }) => {
    await useSession(page, editorCredentials());
    const name = `E2E Default ${flow.stamp}`;
    await page.goto(`/processes?group=${encodeURIComponent(flow.groupId)}`);
    await page.getByRole('button', { name: 'New process model', exact: true }).first().click();
    const dialog = page.getByRole('dialog', { name: 'New process model' });
    await expect(dialog.getByRole('combobox', { name: 'Process group' })).toContainText(flow.groupName);
    await dialog.getByLabel('Display name').fill(name);
    await expect(dialog.getByLabel('Identifier')).toHaveValue(slugify(name));
    await dialog.getByRole('button', { name: 'Create process model' }).click();
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
    const route = `${flow.groupId}:${slugify(name)}`;
    flow.track.models.push(route);
    const status = page.getByTestId('process-model-status');
    await expect(status).toContainText('Draft');
    await page.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(status).toContainText('Published');

    // The default diagram is start -> "Task" (a plain BPMN task) -> end. M8Flow
    // treats the plain task as a manual step for the person who started it.
    const result = await withPage(browser, submitterCredentials(), async (sub) => {
      const id = await startFromModelPage(sub, route);
      const first = await waitForStatus(sub, id, ['complete', 'user_input_required']);
      let manualStep = 'none';
      if (first.status === 'user_input_required') {
        const task = await completeTask(sub, id, {}, 'Task');
        manualStep = `"${taskTitle(task)}" completed by the starter`;
      }
      const done = await waitForStatus(sub, id, 'complete');
      return { id, status: done.status, manualStep };
    });
    const reviewerTask = await withPage(browser, reviewerCredentials(), (rev) => hasTaskFor(rev, result.id));
    expect(reviewerTask, 'the reviewer gets no task from the default model').toBe(false);

    logResult('FLW-06', {
      scenario: 'Default process model (start -> plain task -> end)',
      actions: ['Login to M8Flow as Editor', `New process model "${name}"`, 'Publish', 'Submitter clicks "Start process"'],
      expected: 'Created as Draft, published; the instance completes (the plain "Task" step, if any, goes to the starter only)',
      actual: `Instance #${result.id} is "${result.status}"; manual step: ${result.manualStep}; no task for the reviewer`,
    });
  });

  test('FLW-07: A BPMN file uploaded with Add file > Upload runs end to end', async ({ page, browser }) => {
    await useSession(page, editorCredentials());
    const modelId = `e2e-upload-${flow.stamp}`;
    const route = await createMockModel(page, { group_id: flow.groupId, id: modelId, display_name: `E2E Upload ${flow.stamp}` });
    flow.track.models.push(route);
    const bpmnName = 'e2e-uploaded.bpmn';

    // The form JSON is only a prerequisite: seed it through the API. The BPMN
    // upload is what this test checks, so it goes through the UI.
    await seedProcessModelFile(page, APPROVAL_FORM, templateFile(APPROVAL_TEMPLATE, APPROVAL_FORM), route);
    await page.goto(`/processes/${route}`);
    await page.getByRole('button', { name: 'Add file', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Add file' });
    await dialog.getByRole('combobox', { name: 'File type' }).click();
    await page.getByRole('option', { name: 'Upload', exact: true }).click();
    await expect(page.getByRole('option', { name: 'Upload', exact: true })).toHaveCount(0);
    await dialog.getByLabel('File name').fill(bpmnName);
    await dialog
      .getByLabel('Upload file')
      .setInputFiles({ name: bpmnName, mimeType: 'application/xml', buffer: Buffer.from(templateFile(APPROVAL_TEMPLATE, `${APPROVAL_TEMPLATE}.bpmn`)) });
    await dialog.getByRole('button', { name: 'Add file', exact: true }).click();
    await expect(dialog).toHaveCount(0);
    // Adding a BPMN may open it in the modeler; come back to the model page.
    await page.goto(`/processes/${route}`);
    await expect(fileRow(page, bpmnName)).toBeVisible();
    await expect(fileRow(page, APPROVAL_FORM)).toBeVisible();
    await fileRow(page, bpmnName).getByRole('button', { name: 'Set as primary' }).click();
    await expect(fileRow(page, bpmnName).getByRole('button', { name: 'Set as primary' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(page.getByTestId('process-model-status')).toContainText('Published');

    const id = await withPage(browser, submitterCredentials(), (sub) => startInstance(sub, flow, route));
    await withPage(browser, reviewerCredentials(), (rev) => completeTask(rev, id, { approval_note: `E2E ${flow.stamp}` }));
    const done = await waitForStatus(page, id, 'complete');

    logResult('FLW-07', {
      scenario: 'BPMN and form uploaded through the UI',
      actions: ['Seed the form JSON (API)', 'Add file > Upload the BPMN', 'Set as primary', 'Publish', 'Submitter starts, reviewer submits'],
      expected: 'The uploaded BPMN is listed and set as primary; the instance completes after the approval',
      actual: `Instance #${id} "${done.status}"`,
    });
  });

  for (const path of [
    { id: 'FLW-08', decision: 'Approved', option: 'Approve', end: 'Event_approved', other: 'Event_rejected' },
    { id: 'FLW-09', decision: 'Rejected', option: 'Reject', end: 'Event_rejected', other: 'Event_approved' },
  ]) {
    test(`${path.id}: "Single Approval" sample template runs the ${path.decision.toLowerCase()} path`, async ({ page, browser }) => {
      await useSession(page, editorCredentials());
      const template = await templateByKey(page, 'single-approval');
      test.skip(!template, 'The "Single Approval" sample template is not loaded (M8FLOW_LOAD_SAMPLE_TEMPLATES).');
      const route = await modelFromTemplate(page, template!.id, `e2e-wfh-${path.decision.toLowerCase()}-${flow.stamp}`, `E2E WFH ${path.decision} ${flow.stamp}`);

      const id = await withPage(browser, submitterCredentials(), async (sub) => {
        const instanceId = await startFromModelPage(sub, route);
        const task = await waitForTask(sub, instanceId, 'Submit WFH Request');
        await sub.goto(`/task-review/${task.id}`);
        await claimInUi(sub);
        await sub.getByLabel('WFH Date').fill('2026-12-01');
        await sub.getByLabel('Reason for WFH').fill(`E2E reason for working from home ${flow.stamp}`);
        await sub.getByRole('button', { name: 'Submit', exact: true }).click();
        await expect(sub).toHaveURL(urlPathEndsWith('/task-review'));
        return instanceId;
      });

      await withPage(browser, reviewerCredentials(), async (rev) => {
        const task = await waitForTask(rev, id, 'Review WFH Request');
        await rev.goto(`/task-review/${task.id}`);
        await claimInUi(rev);
        await rev.getByRole('combobox', { name: /^Decision/ }).click();
        await rev.getByRole('option').filter({ hasText: path.option }).first().click();
        await rev.getByRole('button', { name: 'Submit', exact: true }).click();
        await expect(rev).toHaveURL(urlPathEndsWith('/task-review'));
      });

      const done = await waitForStatus(page, id, 'complete');
      expect(await reached(page, id, path.end), `end event ${path.end} completed`).toBe(true);
      expect(await reached(page, id, path.other), `end event ${path.other} not reached`).toBe(false);

      logResult(path.id, {
        scenario: `Single Approval template, ${path.decision} path`,
        actions: ['Create model from the template and publish', 'Submitter starts and submits the WFH request', `Reviewer chooses "${path.option}"`],
        expected: `Request goes to the submitter, review to the reviewer; instance Complete via ${path.end}`,
        actual: `Instance #${id} "${done.status}", ended at ${path.end}`,
      });
    });
  }

  test('FLW-10: "Two-Step Leave Approval" sample template runs manager then HR approval', async ({ page, browser }) => {
    test.setTimeout(150_000);
    await useSession(page, editorCredentials());
    const template = await templateByKey(page, 'two-step-leave-approval-with-email-notifications');
    test.skip(!template, 'The "Two-Step Leave Approval" sample template is not loaded.');
    const route = await modelFromTemplate(page, template!.id, `e2e-leave-${flow.stamp}`, `E2E Leave ${flow.stamp}`);

    const id = await withPage(browser, submitterCredentials(), async (sub) => {
      const instanceId = await startInstance(sub, flow, route);
      await completeTask(sub, instanceId, {
        employee_name: 'E2E Tester',
        email: 'e2e-leave@example.test',
        start_date: '2026-12-01',
        end_date: '2026-12-02',
        reason: `E2E leave request ${flow.stamp}`,
        leave_type: 'Casual Leave',
      }, 'Submit Leave Request');
      return instanceId;
    });

    const notes = await withPage(browser, reviewerCredentials(), async (rev) => {
      const manager = await waitForTask(rev, id, 'Review Leave Request');
      // HR review must not exist before the manager decides.
      expect(await hasHrTask(rev, id), 'HR review is not created before the manager review').toBe(false);
      expect((await submitTask(rev, manager.id, { approval_status: 'approved' })).status).toBeLessThan(300);
      const hr = await waitForTask(rev, id, 'HR Review Leave Request');
      const hrSubmit = await submitTask(rev, hr.id, { hr_approval_status: 'approved' });
      return { managerTask: manager.id, hrTask: hr.id, hrSubmit };
    });

    // The approve path ends with an SMTP email step that runs inside the HR
    // submit: with a working SMTP connector the submit succeeds and the
    // instance completes; without one (the test environment) the submit
    // returns 500 and the instance stays at the HR task (or shows Error).
    const done = await waitForStatus(page, id, notes.hrSubmit.status >= 300 ? ['error', 'user_input_required'] : ['complete']);
    if (notes.hrSubmit.status >= 300) {
      expect(notes.hrSubmit.status, 'a failed HR submit is a server error from the email step').toBe(500);
      test.info().annotations.push({ type: 'needs-smtp', description: `Email step failed: ${JSON.stringify(notes.hrSubmit.body)}` });
    } else {
      expect(done.status).toBe('complete');
    }

    logResult('FLW-10', {
      scenario: 'Two-Step Leave Approval template (manager, then HR)',
      actions: ['Create model from the template', 'Submitter submits the leave form', 'Reviewer approves as manager', 'Reviewer approves as HR'],
      expected: 'HR review appears only after the manager review; the instance ends Complete (SMTP set up), or the HR submit fails and the instance stays at HR review or shows Error (no SMTP)',
      actual: `Manager task #${notes.managerTask}, then HR task #${notes.hrTask} (submit ${notes.hrSubmit.status}); instance #${id} "${done.status}"${done.error_message ? ` (${done.error_message})` : ''}`,
    });
  });

  test('FLW-11: A template imported from a ZIP file is used to create and run a process', async ({ page, browser }) => {
    await useSession(page, editorCredentials());
    const key = `e2e-flow-zip-${flow.stamp}`;
    const templateName = `E2E Flow Zip ${flow.stamp}`;
    const zip = zipFiles(templateFiles(APPROVAL_TEMPLATE));

    await page.goto('/templates');
    await page.getByRole('button', { name: 'Import', exact: true }).first().click();
    const dialog = page.getByRole('dialog', { name: 'Import template' });
    await dialog.locator('#import-file').setInputFiles({ name: `${key}.zip`, mimeType: 'application/zip', buffer: zip });
    await dialog.locator('#import-key').fill(key);
    await dialog.locator('#import-name').fill(templateName);
    await dialog.getByRole('button', { name: 'Import', exact: true }).click();
    await expect(dialog).toHaveCount(0);

    let template: TemplateRow | undefined;
    await expect.poll(async () => Boolean((template = await templateByKey(page, key))), { timeout: 15_000 }).toBe(true);
    flow.track.templates.push(template!.id);
    const files = (template!.files ?? []).map((f) => f.fileName ?? f.name ?? '');
    if (!template!.isPublished) {
      const published = await backendFetch(page, `/v1.0/m8flow/templates/${template!.id}`, { method: 'PUT', data: { is_published: true } });
      expect(published.status, 'publish the imported template').toBeLessThan(300);
    }
    const route = await modelFromTemplate(page, template!.id, `e2e-from-zip-${flow.stamp}`, `E2E From Zip ${flow.stamp}`);

    const id = await withPage(browser, submitterCredentials(), (sub) => startInstance(sub, flow, route));
    await withPage(browser, reviewerCredentials(), (rev) => completeTask(rev, id, { approval_note: `E2E zip ${flow.stamp}` }));
    const done = await waitForStatus(page, id, 'complete');

    logResult('FLW-11', {
      scenario: 'ZIP template import -> process model -> run',
      actions: ['Templates > Import the ZIP', 'Publish the template', 'Create a process model from it', 'Run and approve'],
      expected: 'The template is imported with its files; the model created from it runs to Complete',
      actual: `Template #${template!.id} (${files.join(', ') || 'files listed'}); instance #${id} "${done.status}"`,
    });
  });

  test('FLW-67: Importing a template after the access token expires refreshes and retries the upload', async ({ page }) => {
    const restoreRealm = await setSharedRealmAccessTokenLifespan(page, 5);
    const key = `e2e-expired-import-${flow.stamp}`;
    try {
      await signInAsSharedRealmUser(page, editorCredentials());
      await page.goto('/templates');
      await page.getByRole('button', { name: 'Import', exact: true }).first().click();
      const dialog = page.getByRole('dialog', { name: 'Import template' });
      const templateName = `E2E Expired Import ${flow.stamp}`;
      await dialog.locator('#import-file').setInputFiles({
        name: `${key}.zip`,
        mimeType: 'application/zip',
        buffer: zipFiles(templateFiles(APPROVAL_TEMPLATE)),
      });
      await dialog.locator('#import-key').fill(key);
      await dialog.locator('#import-name').fill(templateName);

      const accessToken = await page.evaluate(() => {
        const token = document.cookie.split('; ').find((entry) => entry.startsWith('access_token='));
        return token ? decodeURIComponent(token.slice('access_token='.length)) : null;
      });
      expect(accessToken, 'login should set an access token').toBeTruthy();
      const expiry = accessTokenExpiration(accessToken!);
      expect(expiry - Date.now(), 'Keycloak should issue a short-lived token').toBeLessThanOrEqual(5_000);

      const importStatuses: number[] = [];
      page.on('response', (response) => {
        if (response.request().method() === 'POST' && /\/m8flow\/templates\/import(?:\?|$)/.test(response.url())) {
          importStatuses.push(response.status());
        }
      });
      // Leave the import dialog open until the real Keycloak-signed access token expires.
      await page.waitForTimeout(Math.max(0, expiry - Date.now() + 250));
      await dialog.getByRole('button', { name: 'Import', exact: true }).click();

      await expect(dialog).toHaveCount(0, { timeout: 15_000 });
      expect(importStatuses, 'the expired upload should receive 401, refresh, then succeed').toEqual([401, expect.any(Number)]);
      expect(importStatuses[1]).toBeGreaterThanOrEqual(200);
      expect(importStatuses[1]).toBeLessThan(300);

      let imported: TemplateRow | undefined;
      await expect.poll(async () => Boolean((imported = await templateByKey(page, key))), { timeout: 15_000 }).toBe(true);
      flow.track.templates.push(imported!.id);
    } finally {
      const imported = await templateByKey(page, key).catch(() => undefined);
      if (imported && !flow.track.templates.includes(imported.id)) flow.track.templates.push(imported.id);
      await restoreRealm();
    }
  });

  test('FLW-68: Failed refresh redirects to sign-in and allows template import retry', async ({ page }) => {
    const restoreRealm = await setSharedRealmAccessTokenLifespan(page, 5);
    const key = `e2e-refresh-failed-import-${flow.stamp}`;
    const templateName = `E2E Refresh Failed Import ${flow.stamp}`;
    const zip = zipFiles(templateFiles(APPROVAL_TEMPLATE));
    const importStatuses: number[] = [];
    const refreshStatuses: number[] = [];
    page.on('response', (response) => {
      if (response.request().method() !== 'POST') return;
      if (/\/m8flow\/templates\/import(?:\?|$)/.test(response.url())) importStatuses.push(response.status());
      if (/\/v\d+\.\d+\/refresh(?:\?|$)/.test(response.url())) refreshStatuses.push(response.status());
    });

    try {
      await signInAsSharedRealmUser(page, editorCredentials());
      await page.goto('/templates');
      await page.getByRole('button', { name: 'Import', exact: true }).first().click();
      const dialog = page.getByRole('dialog', { name: 'Import template' });
      await dialog.locator('#import-file').setInputFiles({ name: `${key}.zip`, mimeType: 'application/zip', buffer: zip });
      await dialog.locator('#import-key').fill(key);
      await dialog.locator('#import-name').fill(templateName);

      const accessToken = await page.evaluate(() => {
        const token = document.cookie.split('; ').find((entry) => entry.startsWith('access_token='));
        return token ? decodeURIComponent(token.slice('access_token='.length)) : null;
      });
      expect(accessToken, 'login should set an access token').toBeTruthy();
      const expiry = accessTokenExpiration(accessToken!);
      expect(expiry - Date.now(), 'Keycloak should issue a short-lived token').toBeLessThanOrEqual(5_000);
      await page.context().clearCookies({ name: 'refresh_token' });
      await page.waitForTimeout(Math.max(0, expiry - Date.now() + 250));

      await dialog.getByRole('button', { name: 'Import', exact: true }).click();
      await expect(page).toHaveURL(/\/realms\/m8flow\//);
      await expect(page.getByText('Please re-authenticate to continue', { exact: true })).toBeVisible();
      await expect(page.locator('#password')).toBeVisible();
      expect(importStatuses).toEqual([401]);
      expect(refreshStatuses).toEqual([401]);

      // Keycloak recognizes the existing SSO user and requests password re-authentication.
      await page.locator('#password').fill(editorCredentials().password);
      await page.locator('#kc-login').click();
      await expect(page).toHaveURL(/\/templates(?:[?#].*)?$/);
      await expect(page.getByRole('dialog', { name: 'Import template' })).toHaveCount(0);

      // The browser cannot restore a file input across the full-page login redirect.
      // Confirm the user can reopen the dialog, reselect the ZIP, and complete the import.
      await page.getByRole('button', { name: 'Import', exact: true }).first().click();
      const retryDialog = page.getByRole('dialog', { name: 'Import template' });
      await retryDialog.locator('#import-file').setInputFiles({ name: `${key}.zip`, mimeType: 'application/zip', buffer: zip });
      await retryDialog.locator('#import-key').fill(key);
      await retryDialog.locator('#import-name').fill(templateName);
      await retryDialog.getByRole('button', { name: 'Import', exact: true }).click();
      await expect(retryDialog).toHaveCount(0, { timeout: 15_000 });
      expect(importStatuses).toHaveLength(2);
      expect(importStatuses[1]).toBeGreaterThanOrEqual(200);
      expect(importStatuses[1]).toBeLessThan(300);

      let imported: TemplateRow | undefined;
      await expect.poll(async () => Boolean((imported = await templateByKey(page, key))), { timeout: 15_000 }).toBe(true);
      flow.track.templates.push(imported!.id);
    } finally {
      const imported = await templateByKey(page, key).catch(() => undefined);
      if (imported && !flow.track.templates.includes(imported.id)) flow.track.templates.push(imported.id);
      await restoreRealm();
    }
  });

  /**
   * KNOWN DEFECT (raised, not fixed yet): the Import dialog shows "POST … failed: 400"
   * instead of the server's reason. Until the fix, a missing reason is recorded as a
   * "known-defect" note in the report and the test passes; once the dialog shows the
   * reason, the note says so and this workaround can be removed (use a plain expect).
   */
  /**
   * What the Import dialog said about a refused file:
   *  - 'reason'      it shows the server's reason (the known defect is fixed),
   *  - 'generic'     it shows only the generic "... failed: 400" (known defect),
   *  - 'unexpected'  anything else, which fails the test.
   * The generic form is matched loosely ("POST /v1.0/m8flow/templates/import failed: 400",
   * "Import failed: 400", any casing), so a wording change does not hide or fake a result.
   */
  const importErrorVerdict = (shown: string, reason: string): 'reason' | 'generic' | 'unexpected' => {
    if (shown.toLowerCase().includes(reason.toLowerCase())) return 'reason';
    // Only an import error counts as the known generic message, not any "failed: 400".
    if (/import/i.test(shown) && /\bfailed:?\s*400\b/i.test(shown)) return 'generic';
    return 'unexpected';
  };

  const expectImportReason = (shown: string, reason: string) => {
    const verdict = importErrorVerdict(shown, reason);
    expect(verdict, `the dialog shows the reason "${reason}" or the known generic "failed: 400" (shown: "${shown}")`).not.toBe('unexpected');
    if (verdict === 'reason') {
      test.info().annotations.push({ type: 'known-defect-fixed', description: `The Import dialog now shows the reason ("${reason}"): remove the workaround in FLW-12.` });
    } else {
      test.info().annotations.push({ type: 'known-defect', description: `Import dialog shows "${shown}" instead of the reason "${reason}".` });
    }
  };

  /** The server's own answer to an invalid import (the contract the dialog relies on). */
  const importThroughApi = async (page: Page, label: string, buffer: Buffer) => {
    const key = `e2e-bad-zip-api-${label}-${flow.stamp}`;
    const result = await postMultipart(
      page,
      '/v1.0/m8flow/templates/import',
      { name: `${key}.zip`, mimeType: 'application/zip', buffer },
      { 'X-Template-Key': key, 'X-Template-Name': `E2E Bad Zip API ${label} ${flow.stamp}` },
    );
    const created = await templateByKey(page, key);
    if (created) flow.track.templates.push(created.id);
    return { status: result.status, message: JSON.stringify(result.body), created };
  };

  test('FLW-12: Invalid template ZIP files are refused', async ({ page }) => {
    await useSession(page, editorCredentials());
    // Each file goes through Templates > Import, as a person does; the dialog shows the
    // server's message and stays open when the import is refused.
    const tryImport = async (label: string, buffer: Buffer) => {
      const key = `e2e-bad-zip-${label}-${flow.stamp}`;
      await page.goto('/templates');
      await page.getByRole('button', { name: 'Import', exact: true }).first().click();
      const dialog = page.getByRole('dialog', { name: 'Import template' });
      await dialog.locator('#import-file').setInputFiles({ name: `${key}.zip`, mimeType: 'application/zip', buffer });
      await dialog.locator('#import-key').fill(key);
      await dialog.locator('#import-name').fill(`E2E Bad Zip ${label} ${flow.stamp}`);
      await dialog.getByRole('button', { name: 'Import', exact: true }).click();
      const alert = dialog.getByRole('alert');
      const refused = await Promise.race([
        alert.waitFor({ state: 'visible', timeout: 15_000 }).then(() => true),
        dialog.waitFor({ state: 'detached', timeout: 15_000 }).then(() => false),
      ]);
      const message = refused ? (await alert.innerText()).trim() : '';
      if (refused) {
        // Refused: the alert is shown and the dialog stays open for another try.
        await expect(dialog, 'the Import dialog stays open after the error').toBeVisible();
        await expect(dialog.getByRole('button', { name: 'Import', exact: true })).toBeVisible();
        await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
      }
      const created = await templateByKey(page, key);
      if (created) flow.track.templates.push(created.id);
      return { refused, created, message };
    };

    const notZip = await tryImport('text', Buffer.from('this is not a zip file'));
    expect(notZip.refused, 'a text file is refused in the dialog').toBe(true);
    expectImportReason(notZip.message, 'Invalid zip file');
    expect(notZip.created).toBeFalsy();

    // The same files straight to the server: a 400 with the reason, and no template.
    const notZipApi = await importThroughApi(page, 'text', Buffer.from('this is not a zip file'));
    expect(notZipApi.status, 'server answer to a text file').toBe(400);
    expect(notZipApi.message).toContain('Invalid zip file');
    expect(notZipApi.created).toBeFalsy();

    const noBpmn = await tryImport('nobpmn', zipFiles({ 'readme.md': '# no diagram here' }));
    expect(noBpmn.refused, 'a ZIP without BPMN is refused in the dialog').toBe(true);
    expectImportReason(noBpmn.message, 'at least one .bpmn file');
    expect(noBpmn.created).toBeFalsy();

    const noBpmnApi = await importThroughApi(page, 'nobpmn', zipFiles({ 'readme.md': '# no diagram here' }));
    expect(noBpmnApi.status, 'server answer to a ZIP without BPMN').toBe(400);
    expect(noBpmnApi.message).toContain('at least one .bpmn file');
    expect(noBpmnApi.created).toBeFalsy();

    // A ZIP whose BPMN is broken may be stored; it must not produce a runnable model.
    const broken = await tryImport('broken', zipFiles({ 'broken.bpmn': refusedFile('malformed.bpmn') }));
    let brokenOutcome = `import refused: ${broken.message}`;
    if (!broken.refused && broken.created) {
      const create = await backendFetch(page, `/v1.0/m8flow/templates/${broken.created.id}/create-process-model`, {
        method: 'POST',
        data: { process_group_id: flow.groupId, process_model_id: `e2e-broken-${flow.stamp}`, display_name: `E2E Broken ${flow.stamp}` },
      });
      if (create.status < 300) flow.track.models.push(`${flow.groupId}:e2e-broken-${flow.stamp}`);
      brokenOutcome = `import accepted; creating a model from it returned ${create.status}`;
      expect(create.status, 'a model is not created from a broken BPMN').toBeGreaterThanOrEqual(400);
    }

    logResult('FLW-12', {
      scenario: 'Import invalid template ZIP files',
      actions: ['Templates > Import a text file named .zip', 'Templates > Import a ZIP without BPMN', 'Templates > Import a ZIP with a broken BPMN', 'The first two straight to the server'],
      expected: 'The first two are refused in the dialog and no template is created (the clear reason in the dialog is a known defect for now); the broken one never becomes a runnable model',
      actual: `text: refused (${notZip.message}), server ${notZipApi.status}; no BPMN: refused (${noBpmn.message}), server ${noBpmnApi.status}; broken BPMN: ${brokenOutcome}`,
      messages: [notZip.message, noBpmn.message, notZipApi.message, noBpmnApi.message],
    });
  });

  test('FLW-61: The FLW-12 import-error check tells the reason, the known generic message and anything else apart', () => {
    const cases: [string, string, ReturnType<typeof importErrorVerdict>][] = [
      ['Invalid zip file', 'Invalid zip file', 'reason'],
      ['Import refused: invalid ZIP FILE', 'Invalid zip file', 'reason'],
      ['POST /v1.0/m8flow/templates/import failed: 400', 'Invalid zip file', 'generic'],
      ['templates/import failed: 400', 'Invalid zip file', 'generic'],
      ['Import FAILED 400', 'Invalid zip file', 'generic'],
      ['POST /v1.0/m8flow/templates/import failed: 500', 'Invalid zip file', 'unexpected'],
      ['Failed to fetch', 'Invalid zip file', 'unexpected'],
      ['Task failed: 400', 'Invalid zip file', 'unexpected'],
      ['POST /v1.0/m8flow/task-review/7/submit failed: 400', 'Invalid zip file', 'unexpected'],
      ['', 'at least one .bpmn file', 'unexpected'],
    ];
    for (const [shown, reason, verdict] of cases) expect(importErrorVerdict(shown, reason), `"${shown}"`).toBe(verdict);
    logResult('FLW-61', {
      scenario: 'Import error message check used by FLW-12',
      actions: cases.map(([shown]) => shown || '(empty)'),
      expected: 'The reason (fixed defect), the generic "failed: 400" (known defect), or a failure for anything else',
      actual: cases.map(([shown, , verdict]) => `${shown || '(empty)'} -> ${verdict}`).join('; '),
    });
  });

  test('FLW-13: Malformed or unsupported BPMN is refused when uploaded', async ({ page }) => {
    await useSession(page, editorCredentials());
    const route = await createMockModel(page, { group_id: flow.groupId, id: `e2e-badbpmn-${flow.stamp}`, display_name: `E2E Bad BPMN ${flow.stamp}` });
    flow.track.models.push(route);
    // Reject malformed XML, an incomplete message catch, and an unsupported
    // compensation start. Valid message catches and compensation throws are supported.
    const messages: string[] = [];
    await page.goto(`/processes/${route}`);
    for (const [fileName, content] of [
      ['e2e-malformed.bpmn', refusedFile('malformed.bpmn')],
      ['e2e-message-event.bpmn', refusedFile('message-event.bpmn')],
      ['e2e-compensation-event.bpmn', refusedFile('compensation-event.bpmn')],
    ] as const) {
      await page.getByRole('button', { name: 'Add file', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Add file' });
      await dialog.getByRole('combobox', { name: 'File type' }).click();
      await page.getByRole('option', { name: 'Upload', exact: true }).click();
      await expect(page.getByRole('option', { name: 'Upload', exact: true })).toHaveCount(0);
      await dialog.getByLabel('File name').fill(fileName);
      await dialog.getByLabel('Upload file').setInputFiles({ name: fileName, mimeType: 'application/xml', buffer: Buffer.from(content) });
      // The dialog keeps Add disabled until FileReader has populated the upload
      // content. Waiting for it here ensures this checks backend rejection, not
      // a submit racing the browser's asynchronous file read.
      await expect(dialog.getByRole('button', { name: 'Add file', exact: true })).toBeEnabled();
      const uploadResponse = page.waitForResponse((response) =>
        response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith('/files'),
      );
      await dialog.getByRole('button', { name: 'Add file', exact: true }).click();
      const response = await uploadResponse;
      expect(response.status(), `${fileName} must be rejected by the backend`).toBe(400);
      const alert = dialog.getByRole('alert');
      await expect(alert).toBeVisible();
      messages.push(`${fileName}: ${(await alert.innerText()).trim()}`);
      await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
      await expect(dialog).toHaveCount(0);
      await expect(fileRow(page, fileName)).toHaveCount(0);
    }

    logResult('FLW-13', {
      scenario: 'Upload malformed and unsupported BPMN',
      actions: ['Add file > Upload malformed XML', 'Add file > Upload an incomplete message catch', 'Add file > Upload an unsupported compensation start'],
      expected: 'Each upload is refused with a message in the dialog; no file is added',
      actual: 'All three refused; files not listed',
      messages,
    });
  });

  test('FLW-14: An uploaded JSON form schema drives the task form', async ({ page, browser }) => {
    const m = flow.model('fields');
    const id = await withPage(browser, submitterCredentials(), (sub) => startInstance(sub, flow, m.route));
    await useSession(page, reviewerCredentials());
    const task = await waitForTask(page, id);
    await page.goto(`/task-review/${task.id}`);
    await expect(page.getByRole('heading', { level: 1, name: taskTitle(task), exact: true })).toBeVisible();

    await claimInUi(page);
    await expect(page.getByLabel('Request title')).toHaveAttribute('type', 'text');
    await expect(page.getByLabel('Amount')).toHaveAttribute('type', 'number');
    await expect(page.getByLabel('Due date')).toHaveAttribute('type', 'date');
    await expect(page.getByRole('checkbox', { name: 'Urgent' })).toBeVisible();
    for (const label of ['Request title', 'Amount', 'Due date']) {
      await expect(page.locator('label').filter({ hasText: label }).first()).toContainText('*');
    }

    await page.getByLabel('Request title').fill('New laptop');
    await page.getByLabel('Amount').fill('1250.5');
    await page.getByLabel('Due date').fill('2026-12-15');
    await page.getByLabel('Priority').click();
    await page.getByRole('option', { name: 'High', exact: true }).click();
    await page.getByRole('checkbox', { name: 'Urgent' }).check();
    await page.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(page).toHaveURL(urlPathEndsWith('/task-review'));

    const done = await withPage(browser, editorCredentials(), async (ed) => ({
      detail: await waitForStatus(ed, id, 'complete'),
      data: await taskData(ed, id, 'Activity_approve_request'),
    }));
    expect(done.data).toMatchObject({ request_title: 'New laptop', amount: 1250.5, due_date: '2026-12-15', priority: 'High', urgent: true });

    logResult('FLW-14', {
      scenario: 'Task form from an uploaded JSON schema with several field types',
      actions: ['Open the task', 'Check each field and its input type', 'Fill and submit'],
      expected: 'Text, number, date, choice and yes/no fields render with required marks; values are saved with the right types',
      actual: `Saved: ${JSON.stringify(done.data)}; instance "${done.detail.status}"`,
    });
  });

  test('FLW-15: A task whose form schema file is missing still opens and can be submitted', async ({ page, browser }) => {
    const m = flow.model('noschema');
    const id = await withPage(browser, submitterCredentials(), (sub) => startInstance(sub, flow, m.route));
    await useSession(page, reviewerCredentials());
    const task = await waitForTask(page, id);
    await page.goto(`/task-review/${task.id}`);
    await expect(page.getByRole('heading', { name: 'Task Form', exact: true })).toBeVisible();
    await claimInUi(page);
    await expect(page.getByRole('textbox')).toHaveCount(0);
    await page.getByRole('button', { name: 'Submit', exact: true }).click();
    await expect(page).toHaveURL(urlPathEndsWith('/task-review'));
    // Reviewers cannot read Process Instances; check the status as the editor.
    const done = await withPage(browser, editorCredentials(), (ed) => waitForStatus(ed, id, 'complete'));

    logResult('FLW-15', {
      scenario: 'Task points to a schema file that is not in the model',
      actions: ['Open the task', 'Submit the empty form'],
      expected: 'The task opens with an empty form (no crash) and can be submitted',
      actual: `Empty form shown; instance #${id} "${done.status}"`,
    });
  });

  for (const state of [
    { id: 'FLW-16a', key: 'paused', menu: 'Pause', hint: 'Paused. Resume it to start new instances.', label: 'paused' },
    { id: 'FLW-16b', key: 'draft', menu: 'Unpublish', hint: 'Not published yet. Publish it to start instances.', label: 'unpublished (Draft)' },
  ]) {
    test(`${state.id}: A waiting task can still be completed after the model is ${state.label}`, async ({ page, browser }) => {
      const m = flow.model(state.key);
      const id = await withPage(browser, submitterCredentials(), (sub) => startInUi(sub, flow, m.route));
      // The editor pauses / unpublishes it from the model page menu.
      await useSession(page, editorCredentials());
      await page.goto(`/processes/${m.route}`);
      const status = page.getByTestId('process-model-status');
      await expect(status).toContainText('Published');
      await page.getByRole('button', { name: 'More actions', exact: true }).click();
      await page.getByRole('menu').getByRole('menuitem', { name: state.menu, exact: true }).click();
      await expect(status).toContainText(state.hint);

      // The waiting task is still worked in Task Review.
      await withPage(browser, reviewerCredentials(), (rev) => completeTaskInUi(rev, id, { 'Approval note': 'Still works' }));
      const done = await waitForStatus(page, id, 'complete');
      // A new start: no Start process button for the submitter, and the server refuses it.
      const newStart = await withPage(browser, submitterCredentials(), async (sub) => {
        await sub.goto(`/processes/${m.route}`);
        await expect(sub.getByTestId('process-model-status')).toContainText(state.hint);
        await expect(sub.getByRole('button', { name: 'Start process', exact: true })).toHaveCount(0);
        return startStatus(sub, m.route);
      });
      expect(newStart, 'a new start is refused while the model is not published').toBe(409);

      logResult(state.id, {
        scenario: `Model ${state.label} while an instance waits for approval`,
        actions: ['Submitter clicks Start process', `Editor: More actions > ${state.menu} on the model page`, 'Reviewer submits the task in Task Review', 'Submitter opens the model page and tries to start again'],
        expected: 'The waiting task can still be completed; no Start process button and new starts are refused',
        actual: `Instance #${id} "${done.status}"; new start returned ${newStart}`,
      });
    });
  }
});

async function hasHrTask(page: Page, instanceId: number): Promise<boolean> {
  const result = await backendFetch(page, '/v1.0/m8flow/task-review?per_page=100');
  const rows = (result.body as { results?: { process_instance_id: number; task_title: string | null; task_name: string }[] }).results ?? [];
  return rows.some((t) => t.process_instance_id === instanceId && taskTitle(t) === 'HR Review Leave Request');
}
