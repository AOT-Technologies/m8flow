// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import BpmnFactory from 'bpmn-js/lib/features/modeling/BpmnFactory';
import UpdateModdlePropertiesHandler from 'bpmn-js/lib/features/modeling/cmd/UpdateModdlePropertiesHandler';
import CommandStack from 'diagram-js/lib/command/CommandStack';
import EventBus from 'diagram-js/lib/core/EventBus';
import { describe, expect, it, vi } from 'vitest';

vi.mock('bpmn-js-properties-panel', () => ({ useService: vi.fn() }));
vi.mock('@bpmn-io/properties-panel', () => ({ TextAreaEntry: vi.fn(), isTextAreaEntryEdited: vi.fn() }));

import { ComplexGatewayPropertiesProvider, setActivationCondition } from '../lib/features/complexGatewayProperties';

const XML = `<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" targetNamespace="x">
  <bpmn:process id="p"><bpmn:complexGateway id="join" /></bpmn:process>
</bpmn:definitions>`;

async function harness() {
  const moddle = new BpmnModdle();
  const { rootElement } = await moddle.fromXML(XML);
  const commandStack = new CommandStack(new EventBus(), { instantiate: (Handler: any) => new Handler() } as any);
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({} as any));
  const businessObject = rootElement.rootElements[0].flowElements[0];
  const xml = async () => (await moddle.toXML(rootElement)).xml;
  return { element: { type: 'bpmn:ComplexGateway', businessObject }, factory: new BpmnFactory(moddle), commandStack, xml };
}

function groupIds(element: any): string[] {
  let provider: any;
  new (ComplexGatewayPropertiesProvider as any)(
    { registerProvider: (_priority: number, item: any) => { provider = item; } }, (label: string) => label,
  );
  return provider.getGroups(element)([{ id: 'general' }]).map((group: any) => group.id);
}

describe('complex gateway properties', () => {
  it('writes, changes and removes the activation condition, with undo', async () => {
    const { element, factory, commandStack, xml } = await harness();
    const original = await xml();

    setActivationCondition(element, 'activationCount >= 2', factory, commandStack);
    expect(await xml()).toMatch(/<bpmn:activationCondition[^>]*>activationCount &gt;= 2<\/bpmn:activationCondition>/);

    setActivationCondition(element, 'approved', factory, commandStack);
    expect((await xml()).match(/<bpmn:activationCondition/g)).toHaveLength(1);
    setActivationCondition(element, '  ', factory, commandStack);
    expect(await xml()).toBe(original);

    commandStack.undo();
    expect(await xml()).toContain('>approved<');
    commandStack.undo();
    commandStack.undo();
    expect(await xml()).toBe(original);
  });

  it('shows the field on complex gateways only', async () => {
    const { element } = await harness();
    expect(groupIds(element)).toEqual(['general', 'm8flow-complex-gateway']);
    const { businessObject } = element;
    const exclusive = businessObject.$model.create('bpmn:ExclusiveGateway');
    expect(groupIds({ type: 'bpmn:ExclusiveGateway', businessObject: exclusive })).toEqual(['general']);
  });
});
