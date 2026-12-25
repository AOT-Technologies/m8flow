// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Error, name, code and variable on error events.
 *
 * bpmn-js-properties-panel's own error group can create, name and code an
 * error through the command stack. bpmn-js-spiffworkflow swaps it for a group
 * that only picks an existing error, writes the code outside the command stack
 * (no undo, no unsaved-changes mark) and has no variable on an event
 * subprocess start. This keeps the standard group, and adds the variable.
 */
// @ts-expect-error upstream properties panel has no type declarations
import { TextFieldEntry, isTextFieldEntryEdited } from '@bpmn-io/properties-panel';
// @ts-expect-error upstream properties panel has no type declarations
import { useService } from 'bpmn-js-properties-panel';

import { removeGroupsById } from './propertiesPanelGroups';

const STANDARD_GROUP_ID = 'error';
const SPIFF_GROUP_ID = 'error-group';
const KEPT_GROUP_ID = 'm8flow-error';
const VARIABLE_NAME = 'spiffworkflow:VariableName';

function errorOf(element: any): any {
  return element.businessObject.eventDefinitions?.find((item: any) => item.$type === 'bpmn:ErrorEventDefinition')?.errorRef;
}

function variableOf(error: any): any {
  return error?.extensionElements?.get('values').find((item: any) => item.$type === VARIABLE_NAME);
}

/** Spiff keeps the variable on the error itself, so events that share the error share it. */
export function setErrorVariable(element: any, name: string | undefined, factory: any, commandStack: any) {
  const error = errorOf(element);
  if (!error) return;
  const current = error.extensionElements;
  const extensionElements = factory.create('bpmn:ExtensionElements', {
    values: (current?.get('values') ?? []).filter((item: any) => item.$type !== VARIABLE_NAME),
  });
  extensionElements.$parent = error;
  if (name) {
    const variable = factory.create(VARIABLE_NAME, { value: name });
    variable.$parent = extensionElements;
    extensionElements.get('values').push(variable);
  }
  commandStack.execute('element.updateModdleProperties', {
    element,
    moddleElement: error,
    properties: { extensionElements: extensionElements.get('values').length ? extensionElements : undefined },
  });
}

function ErrorVariableEntry(props: any) {
  const { element } = props;
  const factory = useService('bpmnFactory');
  const commandStack = useService('commandStack');
  const debounce = useService('debounceInput');
  const translate: any = useService('translate');
  return TextFieldEntry({
    ...props,
    debounce,
    label: translate('Variable Name'),
    description: translate('The name of the variable to store the payload in'),
    getValue: () => variableOf(errorOf(element))?.value ?? '',
    setValue: (value: string) => setErrorVariable(element, value?.trim(), factory, commandStack),
  });
}

export function ErrorPropertiesProvider(this: any, propertiesPanel: any) {
  // Between the standard provider (1000) and Spiff's (500), which would replace the group.
  propertiesPanel.registerProvider(750, {
    getGroups: () => (groups: any[]) => {
      const standard = groups.find((group) => group.id === STANDARD_GROUP_ID);
      if (standard) standard.id = KEPT_GROUP_ID;
      return groups;
    },
  });
  this.getGroups = (element: any) => (groups: any[]) => {
    const kept = groups.find((group) => group.id === KEPT_GROUP_ID);
    if (!kept) return groups;
    const spiff = groups.find((group) => group.id === SPIFF_GROUP_ID);
    if (element.type === 'bpmn:EndEvent') {
      kept.entries.push(...(spiff?.entries ?? []).filter((entry: any) => entry.id === 'error-payload'));
    } else if (errorOf(element)) {
      kept.entries.push({
        id: 'errorVariable', element, component: ErrorVariableEntry, isEdited: isTextFieldEntryEdited,
      });
    }
    kept.shouldOpen = true;
    return removeGroupsById(groups, [SPIFF_GROUP_ID]);
  };
  propertiesPanel.registerProvider(400, this);
}
(ErrorPropertiesProvider as any).$inject = ['propertiesPanel'];

export const errorPropertiesModule = {
  __init__: ['m8flowErrorPropertiesProvider'],
  m8flowErrorPropertiesProvider: ['type', ErrorPropertiesProvider],
};
