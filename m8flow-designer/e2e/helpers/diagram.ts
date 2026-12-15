// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import type { Locator, Page } from '@playwright/test';

/**
 * Drags a real bpmn-js shape by (dx, dy) via actual mouse events — the
 * only way to flip diagram-js's command-stack-index dirty tracking without
 * touching internals (see BpmnCanvas.tsx). A small three-step approach then
 * settle steps mirrors real pointer movement closely enough for bpmn-js's
 * drag threshold to register a `shape.move` command.
 */
export async function dragShape(page: Page, shape: Locator, dx: number, dy: number): Promise<void> {
  const box = await shape.boundingBox();
  if (!box) {
    throw new Error('dragShape: target shape has no bounding box (not rendered?)');
  }
  const startX = box.x + box.width / 2;
  const startY = box.y + box.height / 2;

  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(startX + dx * 0.2, startY + dy * 0.2, { steps: 3 });
  await page.mouse.move(startX + dx, startY + dy, { steps: 8 });
  await page.mouse.up();
}

/**
 * Selects a bpmn-js element by id (a plain click, not a drag) so the
 * properties panel renders that element's groups. Every phase's e2e spec
 * needs this as its first step — factored out here rather than duplicated
 * per spec file.
 */
export async function selectElement(page: Page, elementId: string): Promise<Locator> {
  const shape = page.locator(`[data-element-id="${elementId}"]`);
  await shape.waitFor({ state: 'visible' });
  // In larger diagrams the palette (left) or a line drawn over the shape (an
  // association, a crossing flow) can cover the middle of it. Hide the palette
  // while clicking, and click the first point of the shape that is not covered.
  const style = await page.addStyleTag({ content: '.djs-palette { visibility: hidden !important; }' });
  try {
    const box = await shape.boundingBox();
    const w = box?.width ?? 0;
    const h = box?.height ?? 0;
    const points = [
      { x: w / 2, y: h / 2 },
      { x: Math.min(12, w / 2), y: Math.min(12, h / 2) },
      { x: Math.max(w - 12, w / 2), y: Math.min(12, h / 2) },
      { x: Math.min(12, w / 2), y: Math.max(h - 12, h / 2) },
      { x: Math.max(w - 12, w / 2), y: Math.max(h - 12, h / 2) },
    ];
    for (const position of points) {
      const free = await shape.click({ position, trial: true, timeout: 1_500 }).then(() => true, () => false);
      if (free) {
        await shape.click({ position });
        return shape;
      }
    }
    await shape.click();
    return shape;
  } finally {
    await style.evaluate((el) => (el as Element).remove()).catch(() => undefined);
  }
}

/**
 * Locates a `@bpmn-io/properties-panel` group by its `data-group-id`
 * (bio-properties-panel prefixes every provider-supplied group id with
 * `group-`, confirmed against m8flow-frontend's useDiagramModeler.ts, which
 * targets the same `bpmn-js-properties-panel` DOM to keep the "M8flow
 * Connectors" group open across panel rebuilds).
 */
export function propertiesPanelGroup(page: Page, groupId: string): Locator {
  return page.locator(`.bio-properties-panel-group[data-group-id="group-${groupId}"]`);
}

async function isPropertiesPanelGroupOpen(group: Locator): Promise<boolean> {
  const classes = (await group.getAttribute('class')) ?? '';
  if (classes.includes('open')) return true;
  const header = group.locator(':scope > .bio-properties-panel-group-header');
  const headerClasses = (await header.getAttribute('class').catch(() => null)) ?? '';
  return headerClasses.includes('open');
}

/**
 * Opens a properties-panel group by id if it isn't already expanded.
 * Idempotent regardless of the group's default expand state, so callers
 * don't need to know which groups start open.
 */
export async function openPropertiesPanelGroup(page: Page, groupId: string): Promise<Locator> {
  const group = propertiesPanelGroup(page, groupId);
  await group.waitFor({ state: 'visible' });
  if (!(await isPropertiesPanelGroupOpen(group))) {
    await group.locator(':scope > .bio-properties-panel-group-header').click();
  }
  return group;
}

/**
 * Morphs a selected BPMN element using bpmn-js ReplaceMenuProvider.
 * Useful for client-side conversion tests; this helper never saves the result.
 */
export async function morphElementType(page: Page, elementId: string, targetTypeLabel: string): Promise<void> {
  const menu = await openChangeElementMenu(page, elementId);
  await menu.getByText(targetTypeLabel, { exact: true }).click();
}

/**
 * Opens bpmn-js's stock "Change element" popup for a shape. Wait on the
 * popup itself — not a fixed sleep — so callers can assert which morphs
 * are present or missing.
 */
export async function openChangeElementMenu(page: Page, elementId: string): Promise<Locator> {
  await selectElement(page, elementId);
  await page.locator('.djs-context-pad .entry[data-action="replace"]').click();
  const menu = page.locator('.djs-popup').last();
  await menu.waitFor({ state: 'visible' });
  return menu;
}

/** Palette entry by bpmn-js `data-action` (e.g. `space-tool`, `create.task`). */
export function paletteEntry(page: Page, action: string): Locator {
  return page.locator(`.djs-palette .entry[data-action="${action}"]`);
}
