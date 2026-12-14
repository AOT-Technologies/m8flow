// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';

import {
  editorCredentials,
  useSession,
} from './helpers/auth';
import { useSeededModelCopy } from './helpers/seedCatalog';
import { dragShape, openChangeElementMenu, selectElement } from './helpers/diagram';
import { SEED_USER_TASK_ELEMENT_ID } from './helpers/fixtures';
import { readProcessModelFile, seedProcessModelFile } from './helpers/seedFixture';

// Works on its own copy of the seeded "E2E Work From Home Request" model (deleted after the tests).
const model = useSeededModelCopy(test, 'modeler-callact', 'work-from-home');
const mappedCallModel = useSeededModelCopy(test, 'modeler-call-mapping', 'work-from-home');

/**
 * Call Activity and multi-instance constructs are now supported by the app.
 * Editing controls should remain available for both constructs. Tests here
 * assert that the modeler exposes them in the right selection context.
 */
test.describe('Process Modeler: Call Activity and multi-instance support', () => {
  test.beforeEach(async ({ page }) => {
    await useSession(page, editorCredentials());
    await page.goto(model.modelerPath());
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  });

  test('A task can be changed into a Call Activity', async ({ page }) => {
    const menu = await openChangeElementMenu(page, SEED_USER_TASK_ELEMENT_ID);
    const callActivityOption = menu.locator('[data-id="replace-with-call-activity"]');
    await expect(callActivityOption).toHaveCount(1);
    await expect(menu.locator('[data-id="replace-with-event-subprocess"]')).toHaveCount(0);
    await callActivityOption.click();
    await expect(page.locator('.bio-properties-panel-group[data-group-id="group-called_element"]')).toBeVisible();
    console.log('A task can be changed into a Call Activity and its Called Element settings are shown.');
  });

  test('Called Element settings are not shown on a regular task', async ({ page }) => {
    await selectElement(page, SEED_USER_TASK_ELEMENT_ID);
    await expect(page.locator('.bio-properties-panel-group[data-group-id="group-called_element"]')).toHaveCount(0);
    console.log('Call Activity settings are hidden on a task.');
  });

  test('Parallel and sequential multi-instance options are offered', async ({ page }) => {
    await selectElement(page, SEED_USER_TASK_ELEMENT_ID);
    await page.locator('.djs-context-pad .entry[data-action="replace"]').click();
    const menu = page.locator('.djs-popup').last();
    await menu.waitFor({ state: 'visible' });
    await expect(menu.locator('[data-id="toggle-parallel-mi"]')).toHaveCount(1);
    await expect(menu.locator('[data-id="toggle-sequential-mi"]')).toHaveCount(1);
    console.log('Parallel and sequential multi-instance options are offered.');
  });

  test('Call Activity data associations survive modeler import, save, and reload', async ({ page }) => {
    await useSession(page, editorCredentials());
    const source = readFileSync(
      new URL('../../m8flow-backend/sample_templates/Call Activity Data Mapping.bpmn', import.meta.url),
      'utf-8',
    );
    await seedProcessModelFile(page, mappedCallModel.primaryFile, source, mappedCallModel.route);

    await page.goto(mappedCallModel.modelerPath());
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
    await expect(page.locator('[data-element-id="eligibilityCall"]')).toBeVisible();
    await selectElement(page, 'eligibilityCall');
    await expect(page.locator('.bio-properties-panel-group[data-group-id="group-called_element"]')).toBeVisible();

    // A canvas edit forces the modeler to serialize and persist the imported BPMN.
    await dragShape(page, page.locator('[data-element-id="prepareRequest"]'), 20, 10);
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();

    const saved = await readProcessModelFile(page, mappedCallModel.primaryFile, mappedCallModel.route);
    expect(saved).toContain('calledElement="Process_customer_eligibility"');
    expect(saved).toContain('dataInputAssociation');
    expect(saved).toContain('<bpmn:sourceRef>customerName</bpmn:sourceRef>');
    expect(saved).toContain('<bpmn:targetRef>callApplicantName</bpmn:targetRef>');
    expect(saved).toContain('dataOutputAssociation');
    expect(saved).toContain('<bpmn:sourceRef>callDecision</bpmn:sourceRef>');
    expect(saved).toContain('<bpmn:targetRef>eligibilityResult</bpmn:targetRef>');
  });
});
