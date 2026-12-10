// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { expect, test } from '@playwright/test';

import {
  editorCredentials,
  useSession,
} from './helpers/auth';
import { catalogDiagramIds, seededModel, useSeededModelCopy } from './helpers/seedCatalog';
import { loadBaseline } from './seed/seed';
import { dragShape } from './helpers/diagram';
import { SEED_PRIMARY_FILE } from './helpers/fixtures';
import { deleteProcessModelFile, seedProcessModelFile } from './helpers/seedFixture';
import { logResult } from './helpers/processesPage';
import { urlPathEndsWith, urlPathHas } from './helpers/urls';

// Works on its own copy of the seeded "E2E Work From Home Request" model (deleted after the tests).
const model = useSeededModelCopy(test, 'modeler', 'work-from-home');

/** The seeded template models: each diagram must open with all its elements drawn (read only, nothing saved). */
const TEMPLATE_MODELS = loadBaseline().catalog.models.filter((m) => m.status === 'published').map((m) => m.id);

/** A real task in the seed diagram, stable across runs (not a synthesized id). */
const DRAG_TARGET_ELEMENT_ID = 'Activity_submit_wfh';

async function gotoModeler(page: import('@playwright/test').Page) {
  await page.goto(model.modelerPath());
  // Readiness gate, not a hard wait: dirty-tracking only attaches once
  // BpmnCanvas's importXML() resolves and the pill flips to Saved.
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await expect(page.locator('.djs-container')).toBeVisible();
}

/**
 * CHK-06..09 — Process Modeler journeys through the live designer → backend
 * seam, against the real seeded wfh-approval.bpmn diagram. See
 * .e2e-agent/research.md for the fixture and .e2e-agent/cases.md for the
 * CHK-08 round-trip rationale (Save is a real, persisting PUT).
 */
test.describe('Process Modeler: open, edit and save', () => {
  test('CHK-06: Open in modeler shows the main process diagram, ready to edit', async ({
    page,
  }) => {
    await useSession(page, editorCredentials());
    await page.goto(model.detailPath);
    await expect(page.getByRole('heading', { name: model.name, exact: true })).toBeVisible();

    await page.getByRole('link', { name: 'Open in modeler' }).click();

    await expect(page).toHaveURL(urlPathHas(`modeler/${SEED_PRIMARY_FILE}`));
    await expect(page.locator('header')).toContainText(SEED_PRIMARY_FILE);
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
    await expect(page.locator('.djs-container')).toBeVisible();
    // A real diagram, not an empty canvas — the seeded task is rendered.
    await expect(page.locator(`[data-element-id="${DRAG_TARGET_ELEMENT_ID}"]`)).toBeVisible();
    console.log('[CHK-06] Open in modeler showed the main process diagram, ready to edit.');
  });

  test('CHK-07: Opening a file that does not exist shows "File not found."', async ({
    page,
  }) => {
    await useSession(page, editorCredentials());

    await page.goto(model.modelerPath('does-not-exist.bpmn'));

    await expect(page.getByText('File not found.', { exact: true })).toBeVisible();
    await expect(page.locator('.djs-container')).toHaveCount(0);
    console.log('[CHK-07] Unknown file shows "File not found." in the modeler.');
  });

  test('CHK-08: A diagram change is saved and still there after reloading the page', async ({
    page,
  }) => {
    await useSession(page, editorCredentials());
    await gotoModeler(page);

    const target = page.locator(`[data-element-id="${DRAG_TARGET_ELEMENT_ID}"]`);
    const originalBox = await target.boundingBox();
    expect(originalBox).not.toBeNull();

    // 1. Edit -> dirty: Save button replaces the Saved pill.
    await dragShape(page, target, 60, 40);
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeVisible();
    await expect(page.getByText('Saved', { exact: true })).toHaveCount(0);

    // 2. Save -> pill returns to Saved.
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();

    // 3. Reload proves the PUT actually persisted (not just client state).
    await page.reload();
    await expect(page.getByText('Saved', { exact: true })).toBeVisible();
    const movedBox = await target.boundingBox();
    expect(movedBox!.x).not.toBeCloseTo(originalBox!.x, 0);
    expect(movedBox!.y).not.toBeCloseTo(originalBox!.y, 0);

    // No restore step: this spec works on its own copy of the seeded model,
    // which is deleted after the tests.
    console.log('[CHK-08] Diagram change was saved and kept after reload.');
  });

  test('CHK-09: Download saves the current diagram as a file', async ({ page }) => {
    await useSession(page, editorCredentials());
    await gotoModeler(page);

    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: 'Download' }).click(),
    ]);

    expect(download.suggestedFilename()).toBe(SEED_PRIMARY_FILE);
    const stream = await download.createReadStream();
    const chunks: Buffer[] = [];
    for await (const chunk of stream) {
      chunks.push(chunk as Buffer);
    }
    const content = Buffer.concat(chunks).toString('utf-8');
    expect(content).toContain('<?xml');
    expect(content).toContain('bpmn:definitions');
    expect(content).toContain(DRAG_TARGET_ELEMENT_ID);
    console.log('[CHK-09] Download saved the current diagram as a file.');
  });

  test('View XML shows the code of the current diagram', async ({ page }) => {
    await useSession(page, editorCredentials());
    await gotoModeler(page);

    await page.getByRole('button', { name: 'View XML' }).click();
    const dialog = page.getByRole('dialog', { name: 'View XML' });
    await expect(dialog).toBeVisible();
    // View XML is now an editable Monaco editor, not a read-only <pre>.
    // Monaco only renders visible lines, so check the top of the document.
    await expect(dialog.getByText(SEED_PRIMARY_FILE, { exact: true })).toBeVisible();
    const editor = dialog.locator('.monaco-editor');
    await expect(editor).toBeVisible();
    await expect(editor.locator('.view-lines')).toContainText('bpmn:definitions');
    // Footer button is "Cancel" for editors and "Close" for read-only users.
    await dialog.getByRole('button', { name: /^(Cancel|Close)$/ }).last().click();
    await expect(dialog).toHaveCount(0);
    console.log('View XML shows the code of the current diagram.');
  });

  test('Leaving with unsaved changes shows a warning, and Stay keeps you in the modeler', async ({
    page,
  }) => {
    await useSession(page, editorCredentials());
    await gotoModeler(page);

    await dragShape(page, page.locator(`[data-element-id="${DRAG_TARGET_ELEMENT_ID}"]`), 40, 20);
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeVisible();

    await page.getByRole('link', { name: 'Process Groups' }).click();
    const dialog = page.getByRole('alertdialog', { name: 'Unsaved changes' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Stay' }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(urlPathHas(`modeler/${SEED_PRIMARY_FILE}`));
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeVisible();
    console.log('Unsaved changes warning shown; Stay kept the modeler open.');
  });

  test('A new text (Markdown) file can be created, opened and deleted', async ({
    page,
  }) => {
    await useSession(page, editorCredentials());
    await gotoModeler(page);

    const stamp = `${Date.now()}`;
    const stem = `e2e-notes-${stamp}`;
    await page.getByRole('button', { name: 'New file' }).click();
    const addDialog = page.getByRole('dialog', { name: 'Add file' });
    await addDialog.getByRole('combobox', { name: 'File type' }).click();
    await page.getByRole('option', { name: 'Markdown' }).click();
    await addDialog.getByLabel('File name').fill(stem);
    await addDialog.getByRole('button', { name: 'Add file' }).click();

    await expect(page).toHaveURL(urlPathEndsWith(`modeler/${stem}.md`));
    await expect(page.locator('.djs-container')).toHaveCount(0);
    await expect(page.locator('.monaco-editor')).toBeVisible();

    await page.getByRole('button', { name: 'Delete' }).click();
    const deleteDialog = page.getByRole('alertdialog', { name: 'Delete file' });
    await expect(deleteDialog).toContainText(`${stem}.md`);
    await deleteDialog.getByRole('button', { name: 'Delete' }).click();
    await expect(page).toHaveURL(model.detailPath);
    console.log('New text (Markdown) file was created, opened and deleted.');
  });

  test('A data (JSON) file opens in the text editor, not the diagram editor', async ({ page }) => {
    await useSession(page, editorCredentials());
    const fileName = `e2e-generic-${Date.now()}.json`;
    await seedProcessModelFile(page, fileName, '{"ok":true}', model.route);
    try {
      await page.goto(model.modelerPath(fileName));
      await expect(page.getByText('Saved', { exact: true })).toBeVisible();
      await expect(page.locator('.djs-container')).toHaveCount(0);
      await expect(page.locator('.monaco-editor')).toBeVisible();
      await expect(page.locator('.monaco-editor')).toContainText('"ok"');
    } finally {
      await deleteProcessModelFile(page, fileName, model.route);
    }
    console.log('Data (JSON) file opened in the text editor, not the diagram editor.');
  });

  for (const modelId of TEMPLATE_MODELS) {
    test(`MOD-ALL ${modelId}: the seeded template diagram opens with every element drawn`, async ({ page }) => {
      const seeded = seededModel(modelId);
      const ids = catalogDiagramIds(modelId);
      await useSession(page, editorCredentials());
      await page.goto(seeded.modelerPath());
      await expect(page.getByText('Saved', { exact: true })).toBeVisible();
      for (const id of ids) {
        await expect(page.locator(`[data-element-id="${id}"]`), `${id} is drawn`).toHaveCount(1);
      }
      logResult(`MOD-ALL ${modelId}`, {
        scenario: `Open the seeded "${seeded.name}" diagram in the modeler`,
        actions: [`Open ${seeded.primaryFile} of the seeded model (nothing is changed)`],
        expected: 'The diagram loads and every shape and line of it is drawn',
        actual: `${ids.length} elements drawn`,
      });
    });
  }
});
