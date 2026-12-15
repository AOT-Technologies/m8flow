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
  configureDataStore, declaredDataStores, DataStorePropertiesProvider, dataStorePropertiesModule, DataStoreDeclarationHandler,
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
  const commandStack = new CommandStack(new EventBus(), {});
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({}));
  commandStack.register('dataStore.addDeclaration', new (DataStoreDeclarationHandler as any)(moddle));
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

  it('reuses declarations and changing a key preserves the original declaration', () => {
    const { element, factory, commandStack } = harness();
    configureDataStore(element, 'original', 'Original', factory, commandStack);
    const original = element.businessObject.dataStoreRef;
    configureDataStore(element, 'new_key', 'New store', factory, commandStack);
    expect(declaredDataStores(element)).toHaveLength(2);
    configureDataStore(element, 'original', 'Renamed label', factory, commandStack);
    expect(element.businessObject.dataStoreRef).toBe(original);
    expect(original.id).toBe('original');
    expect(original.name).toBe('Renamed label');
    commandStack.undo();
    expect(original.name).toBe('Original');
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
