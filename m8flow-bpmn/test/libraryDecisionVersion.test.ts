// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import UpdateModdlePropertiesHandler from 'bpmn-js/lib/features/modeling/cmd/UpdateModdlePropertiesHandler';
import spiffModdle from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';
import CommandStack from 'diagram-js/lib/command/CommandStack';
import EventBus from 'diagram-js/lib/core/EventBus';
import { describe, expect, it, vi } from 'vitest';

const services: Record<string, any> = {};
vi.mock('bpmn-js-properties-panel', () => ({ useService: (name: string) => services[name] }));
vi.mock('@bpmn-io/properties-panel', () => ({ SelectEntry: (props: any) => props, isSelectEntryEdited: vi.fn() }));

import { LibraryDecisionVersionProvider } from '../lib/features/libraryDecisionVersion';
import { LIBRARY_DMN_LATEST_REQUESTED, parseLibraryReference } from '../lib/features/libraryReference';

async function harness(called: string, latest?: number) {
  const moddle = new BpmnModdle({ spiffworkflow: spiffModdle });
  const { rootElement } = await moddle.fromXML(`<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
    xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="x"><bpmn:process id="p">
    <bpmn:businessRuleTask id="rule"><bpmn:extensionElements><spiffworkflow:calledDecisionId>${called}</spiffworkflow:calledDecisionId>
    </bpmn:extensionElements></bpmn:businessRuleTask></bpmn:process></bpmn:definitions>`);
  const eventBus = new EventBus();
  const asked: string[] = [];
  eventBus.on(LIBRARY_DMN_LATEST_REQUESTED, (event: any) => { asked.push(event.key); return latest; });
  const commandStack = new CommandStack(eventBus, { instantiate: (Handler: any) => new Handler() } as any);
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({} as any));
  Object.assign(services, {
    moddle, commandStack, eventBus,
    translate: (text: string, values: any = {}) => text.replace('{version}', values.version),
  });
  const element = { businessObject: rootElement.rootElements[0].flowElements[0] };
  let provider: any;
  new (LibraryDecisionVersionProvider as any)({ registerProvider: (_: number, item: any) => { provider = item; } });
  const group = () => provider.getGroups(element)([
    { id: 'business_rule_properties', entries: [{ id: 'decision', element, label: 'Select' }, { id: 'launch' }] },
  ])[0];
  const field = () => {
    const entry = group().entries[1];
    return entry.component(entry);
  };
  const decision = () => {
    const entry = group().entries[0];
    return entry.component(entry);
  };
  return { field, decision, eventBus, group, asked, xml: async () => (await moddle.toXML(rootElement)).xml };
}

describe('library decision version', () => {
  it('offers latest and every published version, and changes only the version', async () => {
    const { field, asked, xml } = await harness('library:discounts:discount@latest', 2);
    expect(field().getValue()).toBe('latest');
    expect(field().getOptions()).toEqual([
      { value: 'latest', label: 'Latest' }, { value: '2', label: 'Version 2' }, { value: '1', label: 'Version 1' },
    ]);
    expect(asked).toEqual(['discounts']);

    field().setValue('1');
    expect(await xml()).toContain('<spiffworkflow:calledDecisionId>library:discounts:discount@1</');
    expect(field().getValue()).toBe('1');
    field().setValue('latest');
    expect(await xml()).toContain('>library:discounts:discount@latest</');
  });

  it('labels the empty option of the decision list, and choosing it clears the decision', async () => {
    const { decision, eventBus, xml } = await harness('discount');
    expect(decision().getOptions()).toEqual([{ value: '', label: 'No decision selected' }]);
    eventBus.on('spiff.dmn_files.requested', () =>
      eventBus.fire('spiff.dmn_files.returned', { options: [{ value: 'discount', label: 'rules.dmn' }] }));
    expect(decision().getValue()).toBe('discount');
    expect(decision().getOptions()[1]).toEqual({ value: 'discount', label: 'rules.dmn' });
    decision().setValue('');
    expect(await xml()).not.toContain('>discount<');
  });

  it('keeps showing a saved version the library does not list', async () => {
    const { field } = await harness('library:gone:discount@3');
    expect(field().getOptions().map((option: any) => option.value)).toEqual(['latest', '3']);
  });

  it("leaves a decision from the model's own files alone", async () => {
    const { group } = await harness('discount');
    expect(group().entries.map((entry: any) => entry.id)).toEqual(['decision', 'launch']);
  });

  it('reads the forms the backend writes and rejects others', () => {
    expect(parseLibraryReference(' library:a-b:order.total@latest-4\n')).toEqual({
      decision: 'library:a-b:order.total', key: 'a-b', decisionId: 'order.total', version: 'latest',
    });
    for (const text of ['library:a:b', 'library:a:b@', 'library:a:b@next', 'discount', '', undefined]) {
      expect(parseLibraryReference(text)).toBeNull();
    }
  });
});
