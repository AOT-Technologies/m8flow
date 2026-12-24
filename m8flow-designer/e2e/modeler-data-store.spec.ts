// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { expect, test } from '@playwright/test';

import {
  editorCredentials,
  useSession,
} from './helpers/auth';
import { useSeededModelCopy } from './helpers/seedCatalog';
import { openChangeElementMenu, openPropertiesPanelGroup, paletteEntry, selectElement } from './helpers/diagram';

/** Persistent Data Store authoring uses an isolated seeded model copy. */
const GUARD_FILE = 'order-fulfilment.bpmn';
const DATA_OBJECT_ID = 'order_ref';

// Works on its own copy of the seeded "E2E Order Fulfilment" model (deleted after the tests).
const model = useSeededModelCopy(test, 'modeler-datastore', 'order-fulfilment');

test.describe('Process Modeler: persistent Data Stores', () => {
  test.beforeEach(async ({ page }) => {
    await useSession(page, editorCredentials());
    await page.goto(model.modelerPath(GUARD_FILE));
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  });

  test('The toolbar shows recognizable palette icons and tooltips in both themes', async ({ page }) => {
    await expect(paletteEntry(page, 'space-tool')).toBeVisible();
    await expect(paletteEntry(page, 'create.intermediate-event')).toBeVisible();
    await expect(paletteEntry(page, 'create.subprocess-expanded')).toBeVisible();
    await expect(paletteEntry(page, 'create.participant-expanded')).toBeVisible();
    await expect(paletteEntry(page, 'create.group')).toBeVisible();

    const dataStore = paletteEntry(page, 'create.data-store');
    const dataObject = paletteEntry(page, 'create.data-object');
    const handTool = paletteEntry(page, 'hand-tool');
    await expect(dataStore).toBeVisible();
    await expect(dataStore).toHaveAttribute('title', 'Create data store reference');

    const lightThemeToggle = page.getByRole('button', { name: 'Switch to light theme' });
    if (await lightThemeToggle.isVisible()) {
      await lightThemeToggle.click();
    }

    for (const theme of ['light', 'dark']) {
      await test.step(`Verify ${theme} theme`, async () => {
        if (theme === 'dark') {
          await page.getByRole('button', { name: 'Switch to dark theme' }).click();
          await expect(page.locator('html')).toHaveClass(/\bdark\b/);
        } else {
          await expect(page.locator('html')).not.toHaveClass(/\bdark\b/);
        }

        const entries = page.locator('.djs-palette .entry[data-action]:visible');
        for (const entry of await entries.all()) {
          const action = await entry.getAttribute('data-action');
          await expect(entry).toHaveAttribute('title', /\S/);
          const mask = await entry.evaluate((el) => getComputedStyle(el, '::before').maskImage);
          expect(mask, `Palette icon for ${action}`).toMatch(/^url\(/);
        }

        await page.mouse.move(1, 1);
        const normalBackground = await dataObject.evaluate((el) => getComputedStyle(el).backgroundColor);
        const normalColor = await dataObject.evaluate((el) => getComputedStyle(el).color);
        await expect(dataStore).toHaveCSS('background-color', normalBackground);
        await expect(dataStore).toHaveCSS('color', normalColor);

        await dataObject.hover();
        const hoverBackground = await dataObject.evaluate((el) => getComputedStyle(el).backgroundColor);
        const hoverColor = await dataObject.evaluate((el) => getComputedStyle(el).color);
        expect(hoverBackground).not.toBe(normalBackground);
        await dataStore.hover();
        await expect(dataStore).toHaveCSS('background-color', hoverBackground);
        await expect(dataStore).toHaveCSS('color', hoverColor);
        expect(await dataStore.evaluate((el) => getComputedStyle(el, '::before').maskImage)).toMatch(/^url\(/);

        await handTool.click();
        await page.mouse.move(1, 1);
        await expect(handTool).toHaveClass(/\bhighlighted-entry\b/);
        await expect(handTool).toHaveCSS('background-color', hoverBackground);
        expect(await handTool.evaluate((el) => getComputedStyle(el, '::before').maskImage)).toMatch(/^url\(/);
        await page.keyboard.press('Escape');
      });
    }
  });

  test('A data object can be changed into a Data Store', async ({ page }) => {
    const menu = await openChangeElementMenu(page, DATA_OBJECT_ID);
    await expect(menu.locator('[data-id="replace-with-data-store-reference"]')).toBeVisible();
    await menu.locator('[data-id="replace-with-data-store-reference"]').click();
    const group = await openPropertiesPanelGroup(page, 'custom-datastore-properties');
    const keyInput = group.locator('[data-entry-id="persistent-store-key"] input');
    await expect(keyInput).toBeVisible();
    await expect(keyInput).toBeEditable();
  });

  test('Data Store settings are not shown on a task', async ({ page }) => {
    await selectElement(page, 'enter_order');
    await expect(
      page.locator('.bio-properties-panel-group[data-group-id="group-custom-datastore-properties"]'),
    ).toHaveCount(0);
  });
});
