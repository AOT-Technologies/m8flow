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

  test('The toolbar offers Data Store references', async ({ page }) => {
    await expect(paletteEntry(page, 'space-tool')).toBeVisible();
    await expect(paletteEntry(page, 'create.intermediate-event')).toBeVisible();
    await expect(paletteEntry(page, 'create.subprocess-expanded')).toBeVisible();
    await expect(paletteEntry(page, 'create.participant-expanded')).toBeVisible();
    await expect(paletteEntry(page, 'create.group')).toBeVisible();
    await expect(paletteEntry(page, 'create.data-store')).toBeVisible();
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
