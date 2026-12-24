// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import Ids from 'ids';
import CommandStack from 'diagram-js/lib/command/CommandStack';
import EventBus from 'diagram-js/lib/core/EventBus';
import UpdateModdlePropertiesHandler from 'bpmn-js/lib/features/modeling/cmd/UpdateModdlePropertiesHandler';
import { describe, expect, it, vi } from 'vitest';
import { useService } from 'bpmn-js-properties-panel';
import { TextFieldEntry } from '@bpmn-io/properties-panel';
import spiffModdle from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';
import m8flowModdle from '../lib/moddle/m8flow.json';
import {
  manualRetriesValue,
  ManualRetryPropertiesBehavior,
  ManualRetryPropertiesProvider,
  manualRetryPropertiesModule,
  setManualRetries,
} from '../lib/features/manualRetryProperties';

vi.mock('bpmn-js-properties-panel', () => ({ useService: vi.fn() }));
vi.mock('@bpmn-io/properties-panel', () => ({ TextFieldEntry: vi.fn() }));

function harness(taskType = 'bpmn:ServiceTask') {
  const moddle = new BpmnModdle({ spiffworkflow: spiffModdle, m8flow: m8flowModdle });
  moddle.ids = new Ids([32, 36, 1]);
  const definitions = moddle.create('bpmn:Definitions', { rootElements: [] });
  const process = moddle.create('bpmn:Process', { id: 'process', flowElements: [] });
  process.$parent = definitions;
  definitions.rootElements.push(process);
  const task = moddle.create(taskType, { id: 'task' });
  task.$parent = process;
  process.flowElements.push(task);
  const element = { type: task.$type, businessObject: task };
  const eventBus = new EventBus();
  const commandStack = new CommandStack(eventBus, { instantiate: (Handler: any) => new Handler() });
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({}));
  return { moddle, definitions, element, commandStack, eventBus };
}

describe('task-level manual retry property', () => {
  it.each(['bpmn:ServiceTask', 'bpmn:ScriptTask'])('writes and round-trips the core override on %s', async (type) => {
    const { moddle, definitions, element, commandStack } = harness(type);
    setManualRetries(element, '5', moddle, commandStack);

    expect(manualRetriesValue(element)).toBe('5');
    const { xml } = await moddle.toXML(definitions);
    expect(xml).toContain('xmlns:m8flow="urn:m8flow:bpmn:extensions"');
    expect(xml).toContain('<m8flow:manualRetries>5</m8flow:manualRetries>');

    const restored = await moddle.fromXML(xml);
    const restoredTask = restored.rootElement.rootElements[0].flowElements[0];
    expect(manualRetriesValue({ businessObject: restoredTask })).toBe('5');
  });

  it('preserves other extensions and supports undo, redo, and clearing to the default', () => {
    const { moddle, element, commandStack } = harness();
    const other = moddle.create('spiffworkflow:InstructionsForEndUser', { value: 'Keep this' });
    const initialExtensions = moddle.create('bpmn:ExtensionElements', { values: [other] });
    initialExtensions.$parent = element.businessObject;
    other.$parent = initialExtensions;
    element.businessObject.extensionElements = initialExtensions;

    setManualRetries(element, '2', moddle, commandStack);
    expect(manualRetriesValue(element)).toBe('2');
    expect(element.businessObject.extensionElements.values).toContain(other);
    commandStack.undo();
    expect(manualRetriesValue(element)).toBe('');
    expect(element.businessObject.extensionElements).toBe(initialExtensions);
    commandStack.redo();
    expect(manualRetriesValue(element)).toBe('2');

    setManualRetries(element, '', moddle, commandStack);
    expect(manualRetriesValue(element)).toBe('');
    expect(element.businessObject.extensionElements.values).toEqual([other]);
  });

  it('supports zero as disabled and ignores negative or fractional values', () => {
    const { moddle, element, commandStack } = harness('bpmn:ScriptTask');
    setManualRetries(element, '0', moddle, commandStack);
    expect(manualRetriesValue(element)).toBe('0');
    setManualRetries(element, '-1', moddle, commandStack);
    setManualRetries(element, '1.5', moddle, commandStack);
    expect(manualRetriesValue(element)).toBe('0');
  });

  it.each(['bpmn:UserTask', 'bpmn:BusinessRuleTask'])(
    'removes a copied retry override when replacing a task with %s',
    (replacementType) => {
      const { moddle, element, commandStack, eventBus } = harness();
      setManualRetries(element, '4', moddle, commandStack);
      const replacementBusinessObject = moddle.create(replacementType, { id: 'task' });
      replacementBusinessObject.extensionElements = element.businessObject.extensionElements;
      const replacement = { type: replacementType, businessObject: replacementBusinessObject };
      new (ManualRetryPropertiesBehavior as any)(eventBus, moddle, commandStack);
      commandStack.register('shape.replace', {
        execute: () => undefined,
        revert: () => undefined,
      });
      commandStack.execute('shape.replace', { newShape: replacement });

      expect(manualRetriesValue(replacement)).toBe('');
      commandStack.undo();
      expect(manualRetriesValue(replacement)).toBe('4');
      commandStack.redo();
      expect(manualRetriesValue(replacement)).toBe('');
    },
  );

  it.each(['bpmn:ServiceTask', 'bpmn:ScriptTask'])(
    'preserves the retry override when replacing a task with %s',
    (replacementType) => {
      const { moddle, element, commandStack, eventBus } = harness();
      setManualRetries(element, '4', moddle, commandStack);
      const replacementBusinessObject = moddle.create(replacementType, { id: 'task' });
      replacementBusinessObject.extensionElements = element.businessObject.extensionElements;
      const replacement = { type: replacementType, businessObject: replacementBusinessObject };

      new (ManualRetryPropertiesBehavior as any)(eventBus, moddle, commandStack);
      commandStack.register('shape.replace', {
        execute: () => undefined,
        revert: () => undefined,
      });
      commandStack.execute('shape.replace', { newShape: replacement });

      expect(manualRetriesValue(replacement)).toBe('4');
    },
  );

  it('offers the retry setting only for Service Tasks and Script Tasks', () => {
    const panel = { registerProvider: vi.fn() };
    const provider = new (ManualRetryPropertiesProvider as any)(panel, (value: string) => value);
    for (const type of ['bpmn:ServiceTask', 'bpmn:ScriptTask']) {
      expect(provider.getGroups(harness(type).element)([]).map((group: any) => group.id))
        .toContain('m8flow_manual_retry_properties');
    }
    expect(provider.getGroups(harness('bpmn:UserTask').element)([])).toEqual([]);
    expect(manualRetryPropertiesModule.manualRetryPropertiesProvider[1]).toBe(ManualRetryPropertiesProvider);
  });

  it('renders the system default in the help text using diagram translator interpolation', () => {
    const { element } = harness();
    const translate = vi.fn((text: string, values?: { count: number }) =>
      values ? text.replace('{count}', String(values.count)) : text);
    vi.mocked(useService).mockImplementation(((name: string) => ({
      moddle: {},
      commandStack: {},
      debounceInput: vi.fn(),
      translate,
    } as Record<string, any>)[name]) as any);
    const panel = { registerProvider: vi.fn() };
    const provider = new (ManualRetryPropertiesProvider as any)(panel, translate);
    const group = provider.getGroups(element)([])[0];

    group.entries[0].component({ element });

    expect(TextFieldEntry).toHaveBeenCalledWith(expect.objectContaining({
      description: 'Maximum additional manual attempts for this task. Leave empty to use the system default (3); 0 disables manual retry.',
    }));
  });
});
