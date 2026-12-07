import BpmnModdle from 'bpmn-moddle';
import { describe, expect, it, vi } from 'vitest';

import {
  associationMappings,
  validateMappingReferences,
  writeMappings,
  type CallActivityProcessIo,
} from '../lib/features/callActivityDataMappingModel';

const BPMN = `<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  id="Definitions_mapping_test" targetNamespace="http://m8flow.test">
  <bpmn:process id="Parent_Process" isExecutable="true">
    <bpmn:dataObject id="customerName" />
    <bpmn:dataObject id="decision" />
    <bpmn:callActivity id="Call_Child" calledElement="Child_Process" />
  </bpmn:process>
  <bpmn:process id="Child_Process" isExecutable="true">
    <bpmn:ioSpecification id="Child_IOSpec">
      <bpmn:dataInput id="patientName" name="patientName" />
      <bpmn:dataOutput id="eligible" name="eligible" />
      <bpmn:inputSet id="Child_InputSet"><bpmn:dataInputRefs>patientName</bpmn:dataInputRefs></bpmn:inputSet>
      <bpmn:outputSet id="Child_OutputSet"><bpmn:dataOutputRefs>eligible</bpmn:dataOutputRefs></bpmn:outputSet>
    </bpmn:ioSpecification>
  </bpmn:process>
</bpmn:definitions>`;

async function importBpmn(xml: string) {
  const moddle = new BpmnModdle();
  const { rootElement } = await moddle.fromXML(xml);
  const parent = rootElement.rootElements.find((item: any) => item.id === 'Parent_Process');
  const callActivity = parent.flowElements.find((item: any) => item.id === 'Call_Child');
  return { moddle, rootElement, parent, callActivity };
}

function applyModdleUpdateCommand() {
  return vi.fn((command: string, context: any) => {
    expect(command).toBe('element.updateModdleProperties');
    Object.assign(context.moddleElement, context.properties);
  });
}

const childIo: CallActivityProcessIo = {
  inputs: [{ id: 'patientName', name: 'patientName' }],
  outputs: [{ id: 'eligible', name: 'eligible' }],
};

describe('call activity data mappings', () => {
  it('authors input and output mappings and preserves them through BPMN XML round-trip', async () => {
    const { moddle, rootElement, callActivity } = await importBpmn(BPMN);
    const commandStack = { execute: applyModdleUpdateCommand() };

    writeMappings(
      { businessObject: callActivity },
      'input',
      [{ source: 'customerName', target: 'patientName' }],
      moddle,
      commandStack,
    );
    writeMappings(
      { businessObject: callActivity },
      'output',
      [{ source: 'eligible', target: 'decision' }],
      moddle,
      commandStack,
    );

    expect(commandStack.execute).toHaveBeenCalledTimes(6);

    const { xml } = await moddle.toXML(rootElement, { format: true });
    expect(xml).toContain('<bpmn:dataInputAssociation');
    expect(xml).toContain('<bpmn:dataOutputAssociation');

    const reloaded = await importBpmn(xml);
    expect(associationMappings({ businessObject: reloaded.callActivity }, 'input')).toEqual([
      { source: 'customerName', target: 'patientName' },
    ]);
    expect(associationMappings({ businessObject: reloaded.callActivity }, 'output')).toEqual([
      { source: 'eligible', target: 'decision' },
    ]);

    const { xml: exportedXml } = await reloaded.moddle.toXML(reloaded.rootElement, { format: true });
    expect(exportedXml).toContain('<bpmn:dataInputAssociation');
    expect(exportedXml).toContain('<bpmn:dataOutputAssociation');
  });

  it.each([
    ['input' as const, [{ source: 'customerName', target: 'patientName' }]],
    ['output' as const, [{ source: 'eligible', target: 'decision' }]],
  ])('authors only the %s direction without creating the other association', async (direction, mapping) => {
    const { moddle, rootElement, callActivity } = await importBpmn(BPMN);
    writeMappings(
      { businessObject: callActivity },
      direction,
      mapping,
      moddle,
      { execute: applyModdleUpdateCommand() },
    );

    const { xml } = await moddle.toXML(rootElement, { format: true });
    expect(xml.includes('<bpmn:dataInputAssociation')).toBe(direction === 'input');
    expect(xml.includes('<bpmn:dataOutputAssociation')).toBe(direction === 'output');

    const reloaded = await importBpmn(xml);
    expect(associationMappings({ businessObject: reloaded.callActivity }, direction)).toEqual(mapping);
    expect(associationMappings(
      { businessObject: reloaded.callActivity },
      direction === 'input' ? 'output' : 'input',
    )).toEqual([]);
  });

  it.each(['input', 'output'] as const)(
    'removes the last %s mapping while preserving the opposite direction',
    async (direction) => {
      const { moddle, rootElement, callActivity } = await importBpmn(BPMN);
      const commandStack = { execute: applyModdleUpdateCommand() };
      writeMappings(
        { businessObject: callActivity },
        'input',
        [{ source: 'customerName', target: 'patientName' }],
        moddle,
        commandStack,
      );
      writeMappings(
        { businessObject: callActivity },
        'output',
        [{ source: 'eligible', target: 'decision' }],
        moddle,
        commandStack,
      );

      writeMappings({ businessObject: callActivity }, direction, [], moddle, commandStack);
      const { xml } = await moddle.toXML(rootElement, { format: true });
      const reloaded = await importBpmn(xml);
      expect(associationMappings({ businessObject: reloaded.callActivity }, direction)).toEqual([]);
      expect(associationMappings(
        { businessObject: reloaded.callActivity },
        direction === 'input' ? 'output' : 'input',
      )).toHaveLength(1);
    },
  );

  it('reports missing parent references and stale child declarations', async () => {
    const { rootElement } = await importBpmn(BPMN);
    expect(validateMappingReferences(
      { source: 'missingParentValue', target: 'oldChildInput' },
      'input',
      rootElement,
      childIo,
    )).toEqual([
      'Parent input "missingParentValue" does not exist in this BPMN file.',
      'Child input "oldChildInput" is not declared by the called process.',
    ]);

    expect(validateMappingReferences(
      { source: 'removedChildOutput', target: 'missingParentValue' },
      'output',
      rootElement,
      childIo,
    )).toEqual([
      'Child output "removedChildOutput" is not declared by the called process.',
      'Parent output "missingParentValue" does not exist in this BPMN file.',
    ]);
  });

  it('accepts parent properties mapped to a declared called-process input', async () => {
    const propertyBpmn = BPMN.replace(
      '<bpmn:dataObject id="customerName" />',
      '<bpmn:property id="customerName" />',
    );
    const { rootElement } = await importBpmn(propertyBpmn);

    expect(validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      rootElement,
      childIo,
    )).toEqual([]);
  });

  it('rejects empty references before writing', () => {
    expect(validateMappingReferences(
      { source: 'customerName', target: '' },
      'input',
      {},
      childIo,
    )).toEqual(['Both mapping references are required.']);
  });
});
