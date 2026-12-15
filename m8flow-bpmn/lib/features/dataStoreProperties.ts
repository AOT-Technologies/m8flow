// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

// @ts-expect-error upstream properties panel has no type declarations
import { SelectEntry, TextFieldEntry } from '@bpmn-io/properties-panel';
// @ts-expect-error upstream properties panel has no type declarations
import { useService } from 'bpmn-js-properties-panel';

export const DATA_STORE_KEY = /^[A-Za-z_][A-Za-z0-9_.-]{0,254}$/;

export function dataStoreDefinitions(element: any): any {
  let object = element.businessObject;
  while (object && object.$type !== 'bpmn:Definitions') object = object.$parent;
  return object;
}

export function declaredDataStores(element: any): any[] {
  return (dataStoreDefinitions(element)?.rootElements ?? []).filter((item: any) => item.$type === 'bpmn:DataStore');
}

export function DataStoreDeclarationHandler(this: any, moddle: any) {
  this.execute = (context: any) => {
    const { definitions, store } = context;
    context.previous ??= definitions.rootElements;
    if (moddle.ids.assigned(store.id) !== store) moddle.ids.claim(store.id, store);
    definitions.set('rootElements', [...context.previous, store]);
    return [context.element];
  };
  this.revert = (context: any) => {
    context.definitions.set('rootElements', context.previous);
    moddle.ids.unclaim(context.store.id);
    return [context.element];
  };
}
(DataStoreDeclarationHandler as any).$inject = ['moddle'];

function DataStoreCommands(eventBus: any, commandStack: any) {
  eventBus.on('diagram.init', () => commandStack.registerHandler('dataStore.addDeclaration', DataStoreDeclarationHandler));
}
(DataStoreCommands as any).$inject = ['eventBus', 'commandStack'];

/** All semantic writes use the command stack, including definition changes. */
export function configureDataStore(element: any, key: string, name: string, factory: any, commandStack: any) {
  if (!DATA_STORE_KEY.test(key)) return;
  const definitions = dataStoreDefinitions(element);
  let store = declaredDataStores(element).find((item: any) => item.id === key);
  const commands: any[] = [];
  if (!store) {
    store = factory.create('bpmn:DataStore', { id: key, name });
    store.$parent = definitions;
    commands.push({
      cmd: 'dataStore.addDeclaration',
      context: { element, definitions, store },
    });
  } else if (name !== store.name) {
    commands.push({
      cmd: 'element.updateModdleProperties',
      context: { element, moddleElement: store, properties: { name } },
    });
  }
  commands.push({
    cmd: 'element.updateModdleProperties',
    context: { element, moddleElement: element.businessObject, properties: { dataStoreRef: store, name } },
  });
  commandStack.execute('properties-panel.multi-command-executor', commands);
}

function StoreEntry(props: any) {
  const { element, field } = props;
  const factory = useService('bpmnFactory');
  const commandStack = useService('commandStack');
  const debounce = useService('debounceInput');
  const moddle = useService('moddle');
  const translate: any = useService('translate');
  const current = () => element.businessObject.dataStoreRef;
  if (field === 'select') {
    return SelectEntry({
      ...props,
      label: translate('Declared store'),
      getValue: () => current()?.id ?? '',
      getOptions: () => [
        { label: translate('Enter a new store key below'), value: '' },
        ...declaredDataStores(element).map((store) => ({ label: `${store.name || store.id} (${store.id})`, value: store.id })),
      ],
      setValue: (key: string) => {
        const store = declaredDataStores(element).find((item) => item.id === key);
        if (store) configureDataStore(element, key, store.name || key, factory, commandStack);
      },
    });
  }
  return TextFieldEntry({
    ...props,
    debounce,
    label: translate(field === 'key' ? 'Store key / script variable' : 'Store label'),
    description: field === 'key'
      ? translate('The same key shares one JSON document across models in this tenant. A new key selects a different store.')
      : undefined,
    getValue: () => current()?.[field === 'key' ? 'id' : 'name'] ?? '',
    validate: field === 'key' ? (key: string) => {
      if (!DATA_STORE_KEY.test(key)) return translate('Use 1–255 characters: a letter or underscore, followed by letters, digits, underscores, dots or hyphens.');
      const assigned = moddle.ids.assigned(key);
      if (assigned && assigned.$type !== 'bpmn:DataStore') return translate('This identifier is already used by another BPMN element.');
      return undefined;
    } : undefined,
    setValue: (value: string) => {
      const key = field === 'key' ? value : current()?.id;
      if (!key || (moddle.ids.assigned(key) && !declaredDataStores(element).some((store) => store.id === key))) return;
      const selected = declaredDataStores(element).find((store) => store.id === key);
      const name = field === 'name' ? value : selected?.name || current()?.name || key;
      configureDataStore(element, key, name, factory, commandStack);
    },
  });
}

export function DataStorePropertiesProvider(this: any, propertiesPanel: any, translate: any) {
  this.getGroups = (element: any) => (groups: any[]) => {
    if ((element.type ?? element.businessObject?.$type) === 'bpmn:DataStoreReference') {
      groups.push({
        id: 'custom-datastore-properties',
        label: translate('Persistent Data Store'),
        entries: ['select', 'key', 'name'].map((field) => ({
          id: `persistent-store-${field}`, element, field, component: StoreEntry,
        })),
      });
    }
    return groups;
  };
  propertiesPanel.registerProvider(500, this);
}
(DataStorePropertiesProvider as any).$inject = ['propertiesPanel', 'translate'];

// Keep declarations when deleting shapes. The upstream interceptor mutates
// rootElements outside the command stack and can remove another pool's store.
function RetainDataStoreDeclarations() {}

export const dataStorePropertiesModule = {
  __init__: ['dataStoreCommands'],
  dataStoreCommands: ['type', DataStoreCommands],
  dataStorePropertiesProvider: ['type', DataStorePropertiesProvider],
  dataStoreInterceptor: ['type', RetainDataStoreDeclarations],
};
