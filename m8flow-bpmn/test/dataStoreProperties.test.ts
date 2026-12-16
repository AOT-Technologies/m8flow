// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import BpmnFactory from 'bpmn-js/lib/features/modeling/BpmnFactory';
import Ids from 'ids';
import CommandStack from 'diagram-js/lib/command/CommandStack';
import EventBus from 'diagram-js/lib/core/EventBus';
import UpdateModdlePropertiesHandler from 'bpmn-js/lib/features/modeling/cmd/UpdateModdlePropertiesHandler';
import { describe, expect, it, vi } from 'vitest';

vi.mock('bpmn-js-properties-panel', () => ({ useService: vi.fn() }));
vi.mock('@bpmn-io/properties-panel', () => ({ SelectEntry: vi.fn(), TextFieldEntry: vi.fn() }));

import {
  configureDataStore, declaredDataStores, DataStorePropertiesProvider, dataStorePropertiesModule,
} from '../lib/features/dataStoreProperties';

function harness() {
  const moddle = new BpmnModdle();
  moddle.ids = new Ids([32, 36, 1]);
  const definitions = moddle.create('bpmn:Definitions', { rootElements: [] });
  const process = moddle.create('bpmn:Process', { id: 'process', flowElements: [] });
  process.$parent = definitions;
  definitions.rootElements.push(process);
  const reference = moddle.create('bpmn:DataStoreReference', { id: 'reference' });
  reference.$parent = process;
  process.flowElements.push(reference);
  const element = { type: reference.$type, businessObject: reference };
  const factory = new BpmnFactory(moddle);
  const eventBus = new EventBus();
  const commandStack = new CommandStack(eventBus, { instantiate: (Handler: any) => new Handler(moddle) });
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({}));
  const registerCommands = dataStorePropertiesModule.dataStoreCommands[1] as (eventBus: any, commandStack: any) => void;
  registerCommands(eventBus, commandStack);
  eventBus.fire('diagram.init');
  commandStack.register('properties-panel.multi-command-executor', {
    preExecute(commands: any[]) { commands.forEach(({ cmd, context }) => commandStack.execute(cmd, context)); },
  });
  return { moddle, definitions, element, factory, commandStack };
}

describe('persistent Data Store properties', () => {
  it('creates, undoes, redoes, and round-trips declarations and references', async () => {
    const { moddle, definitions, element, factory, commandStack } = harness();
    configureDataStore(element, 'shared_store', 'Shared store', factory, commandStack);
    expect(element.businessObject.dataStoreRef.id).toBe('shared_store');
    expect(declaredDataStores(element)).toHaveLength(1);
    commandStack.undo();
    expect(element.businessObject.dataStoreRef).toBeUndefined();
    expect(declaredDataStores(element)).toHaveLength(0);
    expect(moddle.ids.assigned('shared_store')).toBeFalsy();
    commandStack.redo();
    const { xml } = await moddle.toXML(definitions);
    const { rootElement } = await moddle.fromXML(xml);
    expect(rootElement.rootElements[0].flowElements[0].dataStoreRef.id).toBe('shared_store');
  });

  it('removes an unused declaration on key change and restores it on undo', async () => {
    const { moddle, definitions, element, factory, commandStack } = harness();
    const imported = moddle.create('bpmn:DataStore', { id: 'imported' });
    imported.$parent = definitions;
    definitions.rootElements.push(imported);
    configureDataStore(element, 'ord', 'Orders', factory, commandStack);
    const original = element.businessObject.dataStoreRef;
    configureDataStore(element, 'orders', 'Orders', factory, commandStack);
    const replacement = element.businessObject.dataStoreRef;
    expect(declaredDataStores(element)).toEqual([imported, replacement]);
    expect(moddle.ids.assigned('ord')).toBeFalsy();

    commandStack.undo();
    expect(declaredDataStores(element)).toEqual([imported, original]);
    expect(element.businessObject.dataStoreRef).toBe(original);
    expect(original.$parent).toBe(definitions);
    expect(moddle.ids.assigned('ord')).toBe(original);
    expect(moddle.ids.assigned('orders')).toBeFalsy();

    commandStack.redo();
    expect(element.businessObject.dataStoreRef).toBe(replacement);
    expect(moddle.ids.assigned('ord')).toBeFalsy();
    expect(moddle.ids.assigned('orders')).toBe(replacement);
    const { xml } = await moddle.toXML(definitions);
    const { rootElement } = await moddle.fromXML(xml);
    expect(rootElement.rootElements.filter((node: any) => node.$type === 'bpmn:DataStore').map((store: any) => store.id))
      .toEqual(['imported', 'orders']);
    expect(rootElement.rootElements[0].flowElements[0].dataStoreRef.id).toBe('orders');

    configureDataStore(element, 'ord', 'Old key reused', factory, commandStack);
    expect(element.businessObject.dataStoreRef.id).toBe('ord');
    expect(moddle.ids.assigned('ord')).toBe(element.businessObject.dataStoreRef);
  });

  it('reuses a declaration that is referenced in another pool and nested subprocess', () => {
    const { moddle, definitions, element, factory, commandStack } = harness();
    const otherProcess = moddle.create('bpmn:Process', { id: 'other_process' });
    otherProcess.$parent = definitions;
    definitions.rootElements.push(otherProcess);
    const subprocess = moddle.create('bpmn:SubProcess', { id: 'subprocess' });
    subprocess.$parent = otherProcess;
    otherProcess.get('flowElements').push(subprocess);
    const otherReference = moddle.create('bpmn:DataStoreReference', { id: 'other_reference' });
    otherReference.$parent = subprocess;
    subprocess.get('flowElements').push(otherReference);

    configureDataStore(element, 'original', 'Original', factory, commandStack);
    const original = element.businessObject.dataStoreRef;
    configureDataStore({ businessObject: otherReference }, 'original', 'Original', factory, commandStack);
    configureDataStore(element, 'new_key', 'New store', factory, commandStack);
    expect(otherReference.dataStoreRef).toBe(original);
    expect(declaredDataStores(element)).toContain(original);

    configureDataStore(element, 'original', 'Renamed label', factory, commandStack);
    expect(element.businessObject.dataStoreRef).toBe(original);
    expect(declaredDataStores(element)).toEqual([original]);
    commandStack.undo();
    expect(original.name).toBe('Original');
    expect(otherReference.dataStoreRef).toBe(original);
  });

  it('registers a repo-owned editor without a shared options cache', () => {
    const panel = { registerProvider: vi.fn() };
    const provider = new (DataStorePropertiesProvider as any)(panel, (value: string) => value);
    const groups = provider.getGroups({ type: 'bpmn:DataStoreReference' })([]);
    expect(groups[0].entries.map((entry: any) => entry.field)).toEqual(['select', 'key', 'name']);
    expect(dataStorePropertiesModule.dataStorePropertiesProvider[1]).toBe(DataStorePropertiesProvider);
    expect(provider.getGroups({ type: 'bpmn:ScriptTask' })([])).toEqual([]);
  });
});
