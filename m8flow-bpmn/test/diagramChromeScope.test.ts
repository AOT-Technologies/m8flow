// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';

it('keeps the BPMN canvas styles out of the DMN editor, which uses the same class names', () => {
  const css = readFileSync(resolve(process.cwd(), 'lib/assets/diagram-chrome.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  const selectors = [...css.matchAll(/(?:^|\})([^{}]+)\{/g)].flatMap((match) => match[1].split(',')).map((text) => text.trim());
  expect(selectors.length).toBeGreaterThan(50);
  expect(selectors.filter((selector) => !/^(:where\(\.bjs-container\)|\.bjs-container) /.test(selector))).toEqual([]);
});
