// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import BpmnModdle from 'bpmn-moddle';
import spiffModdle from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';
import { fixUnresolvedReferences, normalizeLocalMessageReferences } from '../lib/features/modelerBehaviors';
const source = readFileSync(resolve(process.cwd(), '../m8flow-backend/tests/fixtures/correlated-collaboration.bpmn'), 'utf8');

describe('correlation XML round trip through the Designer moddle', () => {
  it('keeps bindings, qualified references, and expression languages', async () => {
    const moddle = new BpmnModdle({ spiffworkflow: spiffModdle });
    const hooks = new Map<string, (event: any) => string>();
    fixUnresolvedReferences({ on: (event: string, handler: (event: any) => string) => hooks.set(event, handler) });
    const normalized = hooks.get('import.parse.start')!({ xml: source });
    const parsed = await moddle.fromXML(normalized);
    expect(parsed.warnings).toEqual([]);
    const { xml } = await moddle.toXML(parsed.rootElement);
    const restored = await moddle.fromXML(xml);
    expect(restored.warnings).toEqual([]);
    expect(xml).toContain('correlationPropertyBinding');
    expect(xml).toContain('language="python"');
    expect(xml).toContain("order['id']");
    const collaboration = restored.rootElement.rootElements.find((node: any) => node.$type === 'bpmn:Collaboration');
    expect(collaboration.correlationKeys[0].correlationPropertyRef.map((node: any) => node.id)).toEqual(['OrderId', 'Region']);
    const receiver = restored.rootElement.rootElements.find((node: any) => node.id === 'Receiver');
    expect(receiver.correlationSubscriptions[0].correlationKeyRef.id).toBe('OrderKey');
    expect(receiver.correlationSubscriptions[0].correlationPropertyBinding[0].correlationPropertyRef.id).toBe('OrderId');
  });

  it('resolves aliases at the reference scope and leaves foreign references and expressions intact', () => {
    const scoped = source.replace('correlationKeyRef="tns:OrderKey"',
      'xmlns:local="urn:correlated-orders" correlationKeyRef="local:OrderKey"');
    expect(normalizeLocalMessageReferences(scoped)).toContain('correlationKeyRef="OrderKey"');
    const foreign = source.replace('xmlns:tns="urn:correlated-orders"', 'xmlns:tns="urn:foreign"');
    expect(normalizeLocalMessageReferences(foreign)).toBe(foreign);
    expect(normalizeLocalMessageReferences(source)).toContain("order['id']");
  });
});
