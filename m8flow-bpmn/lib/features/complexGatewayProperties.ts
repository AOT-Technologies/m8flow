// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Activation condition on complex gateways: when to continue, for example
 * after two of three branches. Neither bpmn-js-properties-panel nor
 * bpmn-js-spiffworkflow has a field for it.
 */
// @ts-expect-error upstream properties panel has no type declarations
import { TextAreaEntry, isTextAreaEntryEdited } from '@bpmn-io/properties-panel';
// @ts-expect-error upstream properties panel has no type declarations
import { useService } from 'bpmn-js-properties-panel';

export function setActivationCondition(element: any, value: string | undefined, factory: any, commandStack: any) {
  const gateway = element.businessObject;
  const body = value?.trim();
  let activationCondition;
  if (body) {
    activationCondition = factory.create('bpmn:FormalExpression', { body });
    activationCondition.$parent = gateway;
  }
  commandStack.execute('element.updateModdleProperties', {
    element,
    moddleElement: gateway,
    properties: { activationCondition },
  });
}

function ActivationConditionEntry(props: any) {
  const { element } = props;
  const factory = useService('bpmnFactory');
  const commandStack = useService('commandStack');
  const debounce = useService('debounceInput');
  const translate: any = useService('translate');
  return TextAreaEntry({
    ...props,
    debounce,
    label: translate('Activation condition'),
    description: translate(
      'Python expression, checked each time a branch arrives. For example, activationCount >= 2 continues after any two branches.',
    ),
    getValue: () => element.businessObject.activationCondition?.body ?? '',
    setValue: (value: string) => setActivationCondition(element, value, factory, commandStack),
  });
}

export function ComplexGatewayPropertiesProvider(this: any, propertiesPanel: any, translate: any) {
  this.getGroups = (element: any) => (groups: any[]) => {
    if (element.type === 'bpmn:ComplexGateway') {
      groups.push({
        id: 'm8flow-complex-gateway',
        label: translate('Complex gateway'),
        shouldOpen: true,
        entries: [{
          id: 'activationCondition', element, component: ActivationConditionEntry, isEdited: isTextAreaEntryEdited,
        }],
      });
    }
    return groups;
  };
  propertiesPanel.registerProvider(400, this);
}
(ComplexGatewayPropertiesProvider as any).$inject = ['propertiesPanel', 'translate'];

export const complexGatewayPropertiesModule = {
  __init__: ['m8flowComplexGatewayPropertiesProvider'],
  m8flowComplexGatewayPropertiesProvider: ['type', ComplexGatewayPropertiesProvider],
};
