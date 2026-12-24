// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { is } from 'bpmn-js/lib/util/ModelUtil';
// @ts-expect-error upstream properties panel has no type declarations
import { TextFieldEntry } from '@bpmn-io/properties-panel';
// @ts-expect-error upstream properties panel has no type declarations
import { useService } from 'bpmn-js-properties-panel';

export const MANUAL_RETRIES_DEFAULT = 3;
export const MANUAL_RETRIES_GROUP_ID = 'm8flow_manual_retry_properties';

function extensionValues(element: any): any[] {
  return element.businessObject.extensionElements?.values ?? [];
}

export function manualRetriesValue(element: any): string {
  const property = extensionValues(element).find((value: any) =>
    value.$type === 'm8flow:ManualRetries',
  );
  return property?.value ?? '';
}

/**
 * Store only an explicit override. Clearing the field removes the extension,
 * leaving core's system default in effect. All writes go through the command
 * stack so the modeler's undo/redo and dirty-state tracking remain correct.
 */
export function setManualRetries(element: any, value: string, moddle: any, commandStack: any) {
  if (value !== '' && !/^\d+$/.test(value)) return;
  const businessObject = element.businessObject;
  const existing = businessObject.extensionElements;
  const values = extensionValues(element);
  const retained = values.filter((item: any) => item.$type !== 'm8flow:ManualRetries');
  if (value !== '') {
    const property = moddle.create('m8flow:ManualRetries', { value });
    retained.push(property);
  }
  if (existing) {
    retained.forEach((item: any) => { item.$parent = existing; });
    commandStack.execute('element.updateModdleProperties', {
      element,
      moddleElement: existing,
      properties: { values: retained },
    });
    return;
  }

  if (!retained.length) return;
  const extensionElements = moddle.create('bpmn:ExtensionElements', { values: retained });
  extensionElements.$parent = businessObject;
  retained.forEach((item: any) => { item.$parent = extensionElements; });
  commandStack.execute('element.updateModdleProperties', {
    element,
    moddleElement: businessObject,
    properties: { extensionElements },
  });
}

/**
 * bpmn-js copies shared extensionElements when replacing an element. Clear
 * the retry override inside that replace command when the new element type
 * cannot use it, preserving undo/redo as one replacement action.
 */
export function ManualRetryPropertiesBehavior(this: any, eventBus: any, moddle: any, commandStack: any) {
  eventBus.on('commandStack.shape.replace.postExecute', (event: any) => {
    const replacement = event.context.newShape;
    const businessObject = replacement?.businessObject;
    if (
      businessObject
      && !is(businessObject, 'bpmn:ServiceTask')
      && !is(businessObject, 'bpmn:ScriptTask')
      && manualRetriesValue(replacement) !== ''
    ) {
      setManualRetries(replacement, '', moddle, commandStack);
    }
  });
}

(ManualRetryPropertiesBehavior as any).$inject = ['eventBus', 'moddle', 'commandStack'];

function ManualRetriesEntry(props: any) {
  const moddle = useService('moddle');
  const commandStack = useService('commandStack');
  const debounce = useService('debounceInput');
  const translate: any = useService('translate');

  return TextFieldEntry({
    ...props,
    debounce,
    label: translate('Max manual retries'),
    description: translate(
      'Maximum additional manual attempts for this task. Leave empty to use the system default ({count}); 0 disables manual retry.',
      { count: MANUAL_RETRIES_DEFAULT },
    ),
    getValue: () => manualRetriesValue(props.element),
    validate: (value: string) => value !== '' && !/^\d+$/.test(value)
      ? translate('Enter a non-negative whole number, or clear the field to use the system default.')
      : undefined,
    setValue: (value: string) => setManualRetries(props.element, value, moddle, commandStack),
  });
}

export function ManualRetryPropertiesProvider(this: any, propertiesPanel: any, translate: any) {
  this.getGroups = (element: any) => (groups: any[]) => {
    if (is(element, 'bpmn:ServiceTask') || is(element, 'bpmn:ScriptTask')) {
      groups.push({
        id: MANUAL_RETRIES_GROUP_ID,
        label: translate('Retry policy'),
        entries: [{
          id: 'm8flow_max_manual_retries',
          element,
          component: ManualRetriesEntry,
        }],
      });
    }
    return groups;
  };
  propertiesPanel.registerProvider(500, this);
}

(ManualRetryPropertiesProvider as any).$inject = ['propertiesPanel', 'translate'];

export const manualRetryPropertiesModule = {
  __init__: ['manualRetryPropertiesProvider', 'manualRetryPropertiesBehavior'],
  manualRetryPropertiesProvider: ['type', ManualRetryPropertiesProvider],
  manualRetryPropertiesBehavior: ['type', ManualRetryPropertiesBehavior],
};
