// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import BpmnFactory from 'bpmn-js/lib/features/modeling/BpmnFactory';
import UpdateModdlePropertiesHandler from 'bpmn-js/lib/features/modeling/cmd/UpdateModdlePropertiesHandler';
import spiffModdle from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';
import CommandStack from 'diagram-js/lib/command/CommandStack';
import EventBus from 'diagram-js/lib/core/EventBus';
import { describe, expect, it, vi } from 'vitest';

vi.mock('bpmn-js-properties-panel', () => ({ useService: vi.fn() }));
vi.mock('@bpmn-io/properties-panel', () => ({ TextFieldEntry: vi.fn(), isTextFieldEntryEdited: vi.fn() }));

import { ErrorPropertiesProvider, setErrorVariable } from '../lib/features/errorProperties';

const XML = `<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
    xmlns:spiffworkflow="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="x">
  <bpmn:error id="Failed" name="Failed" errorCode="FAILED"><bpmn:extensionElements>
    <spiffworkflow:payloadExpression>details</spiffworkflow:payloadExpression>
  </bpmn:extensionElements></bpmn:error>
  <bpmn:process id="p"><bpmn:subProcess id="handler" triggeredByEvent="true">
    <bpmn:startEvent id="caught"><bpmn:errorEventDefinition errorRef="Failed" /></bpmn:startEvent>
  </bpmn:subProcess></bpmn:process>
</bpmn:definitions>`;

async function harness() {
  const moddle = new BpmnModdle({ spiffworkflow: spiffModdle });
  const { rootElement } = await moddle.fromXML(XML);
  const start = rootElement.rootElements[1].flowElements[0].flowElements[0];
  const commandStack = new CommandStack(new EventBus(), { instantiate: (Handler: any) => new Handler() } as any);
  commandStack.register('element.updateModdleProperties', new UpdateModdlePropertiesHandler({} as any));
  const xml = async () => (await moddle.toXML(rootElement)).xml;
  return { element: { type: 'bpmn:StartEvent', businessObject: start }, factory: new BpmnFactory(moddle), commandStack, xml };
}

/** Groups in the order the real panel builds them: standard, ours at 750, Spiff, ours at 400. */
function groupsFor(element: any) {
  const providers: [number, any][] = [];
  new (ErrorPropertiesProvider as any)({ registerProvider: (priority: number, item: any) => providers.push([priority, item]) });
  const run = (priority: number, groups: any[]) =>
    providers.find(([value]) => value === priority)![1].getGroups(element)(groups);
  const groups = run(750, [{ id: 'general' }, { id: 'error', entries: [{ id: 'errorRef' }, { id: 'errorName' }, { id: 'errorCode' }] }]);
  groups.push({ id: 'error-group', entries: [{ id: 'error-select' }, { id: 'error-code' }, { id: 'error-payload' }] });
  return run(400, groups).map((group: any) => [group.id, group.entries?.map((entry: any) => entry.id)]);
}

describe('error properties', () => {
  it('writes the variable where Spiff reads it, with undo, and keeps other extensions', async () => {
    const { element, factory, commandStack, xml } = await harness();
    const original = await xml();

    setErrorVariable(element, 'failure', factory, commandStack);
    expect(await xml()).toContain('<spiffworkflow:variableName>failure</spiffworkflow:variableName>');
    expect(await xml()).toContain('<spiffworkflow:payloadExpression>details</spiffworkflow:payloadExpression>');

    setErrorVariable(element, 'problem', factory, commandStack);
    expect((await xml()).match(/variableName>/g)).toHaveLength(2);
    setErrorVariable(element, '', factory, commandStack);
    expect(await xml()).toBe(original);

    commandStack.undo();
    commandStack.undo();
    expect(await xml()).toContain('>failure<');
    commandStack.undo();
    expect(await xml()).toBe(original);
  });

  it('offers error, name, code and variable on an event subprocess start', async () => {
    const { element } = await harness();
    expect(groupsFor(element)).toEqual([
      ['general', undefined],
      ['m8flow-error', ['errorRef', 'errorName', 'errorCode', 'errorVariable']],
    ]);
  });

  it('offers no variable until an error is chosen, and keeps the payload on an end event', async () => {
    const { element } = await harness();
    element.businessObject.eventDefinitions[0].errorRef = undefined;
    expect(groupsFor(element)[1][1]).not.toContain('errorVariable');
    expect(groupsFor({ ...element, type: 'bpmn:EndEvent' })[1][1]).toEqual([
      'errorRef', 'errorName', 'errorCode', 'error-payload',
    ]);
  });
});
