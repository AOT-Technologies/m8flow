// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import BpmnModdle from 'bpmn-moddle';
import { describe, expect, it, vi } from 'vitest';

import {
  associationMappings,
  validateMappingReferences,
  validateProcessIoSetMembership,
  writeMappings,
  type CallActivityProcessIo,
} from '../lib/features/callActivityDataMappingModel';

const BPMN = `<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
  id="Definitions_mapping_test" targetNamespace="http://m8flow.test">
  <bpmn:process id="Parent_Process" isExecutable="true">
    <bpmn:property id="customerName" />
    <bpmn:property id="decision" />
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
    ['input' as const, { source: 'customerName', target: 'patientName' }],
    ['output' as const, { source: 'eligible', target: 'decision' }],
  ])('normalizes whitespace when saving an existing %s mapping', async (direction, mapping) => {
    const { moddle, rootElement, callActivity } = await importBpmn(BPMN);
    const commandStack = { execute: applyModdleUpdateCommand() };
    const definitions = rootElement;
    const spacedMapping = {
      source: `  ${mapping.source}  `,
      target: `  ${mapping.target}  `,
    };

    writeMappings({ businessObject: callActivity }, direction, [mapping], moddle, commandStack);
    expect(validateMappingReferences(
      spacedMapping, direction, definitions, childIo, callActivity,
    )).toEqual([]);
    writeMappings(
      { businessObject: callActivity },
      direction,
      [spacedMapping],
      moddle,
      commandStack,
    );

    const { xml } = await moddle.toXML(rootElement, { format: true });
    const reloaded = await importBpmn(xml);
    expect(associationMappings({ businessObject: reloaded.callActivity }, direction)).toEqual([
      mapping,
    ]);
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
    const { rootElement, callActivity } = await importBpmn(BPMN);
    expect(validateMappingReferences(
      { source: 'missingParentValue', target: 'oldChildInput' },
      'input',
      rootElement,
      childIo,
      callActivity,
    )).toEqual([
      'Parent input "missingParentValue" does not exist in this BPMN file.',
      'Child input "oldChildInput" is not declared by the called process.',
    ]);

    expect(validateMappingReferences(
      { source: 'removedChildOutput', target: 'missingParentValue' },
      'output',
      rootElement,
      childIo,
      callActivity,
    )).toEqual([
      'Child output "removedChildOutput" is not declared by the called process.',
      'Parent output "missingParentValue" does not exist in this BPMN file.',
    ]);
  });

  it('accepts parent properties mapped to a declared called-process input', async () => {
    const { rootElement, callActivity } = await importBpmn(BPMN);

    expect(validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      rootElement,
      childIo,
      callActivity,
    )).toEqual([]);
  });

  it('accepts parent data-object references only when their data object is declared', async () => {
    const validBpmn = BPMN.replace(
      '<bpmn:property id="customerName" />',
      '<bpmn:dataObject id="customer_data" />\n    <bpmn:dataObjectReference id="customerName" dataObjectRef="customer_data" />',
    );
    const valid = await importBpmn(validBpmn);
    expect(validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      valid.rootElement,
      childIo,
      valid.callActivity,
    )).toEqual([]);

    const invalidBpmn = validBpmn.replace(
      'dataObjectRef="customer_data"',
      'dataObjectRef="missing_data"',
    );
    const invalid = await importBpmn(invalidBpmn);
    expect(validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      invalid.rootElement,
      childIo,
      invalid.callActivity,
    )).toContain('Parent input references a data object that is not declared in the parent process.');
  });

  it('rejects empty references before writing', () => {
    expect(validateMappingReferences(
      { source: 'customerName', target: '' },
      'input',
      {},
      childIo,
      {},
    )).toEqual(['Both mapping references are required.']);
  });

  it.each([
    [
      'task',
      '<bpmn:task id="customerName" />',
      '<bpmn:task id="decision" />',
    ],
    [
      'event',
      '<bpmn:startEvent id="customerName" />',
      '<bpmn:startEvent id="decision" />',
    ],
    [
      'data store',
      '<bpmn:dataStoreReference id="customerName" />',
      '<bpmn:dataStoreReference id="decision" />',
    ],
  ])('rejects a parent %s as either mapping endpoint', async (_kind, invalidInputXml, invalidOutputXml) => {
    const invalidInputBpmn = BPMN.replace('<bpmn:property id="customerName" />', invalidInputXml);
    const invalidInput = await importBpmn(invalidInputBpmn);
    const inputErrors = validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      invalidInput.rootElement,
      childIo,
      invalidInput.callActivity,
    );
    expect(inputErrors).toContain(_kind === 'data store'
      ? 'Parent input cannot be a data-store reference.'
      : 'Parent input must be a property, data object reference, or process data input.');

    const invalidOutputBpmn = BPMN.replace('<bpmn:property id="decision" />', invalidOutputXml);
    const invalidOutput = await importBpmn(invalidOutputBpmn);
    const outputErrors = validateMappingReferences(
      { source: 'eligible', target: 'decision' },
      'output',
      invalidOutput.rootElement,
      childIo,
      invalidOutput.callActivity,
    );
    expect(outputErrors).toContain(_kind === 'data store'
      ? 'Parent output cannot be a data-store reference.'
      : 'Parent output must be a property, data object reference, or process data output.');
  });

  it('accepts parent process inputs and outputs only when they are in the matching sets', async () => {
    const withProcessIo = BPMN.replace(
      '<bpmn:callActivity',
      `<bpmn:ioSpecification>
        <bpmn:dataInput id="parentInput" name="parentInput" />
        <bpmn:dataOutput id="parentOutput" name="parentOutput" />
        <bpmn:inputSet id="Parent_InputSet"><bpmn:dataInputRefs>parentInput</bpmn:dataInputRefs></bpmn:inputSet>
        <bpmn:outputSet id="Parent_OutputSet"><bpmn:dataOutputRefs>parentOutput</bpmn:dataOutputRefs></bpmn:outputSet>
      </bpmn:ioSpecification>
      <bpmn:callActivity`,
    );
    const { rootElement, callActivity } = await importBpmn(withProcessIo);

    expect(validateMappingReferences(
      { source: 'parentInput', target: 'patientName' }, 'input', rootElement, childIo, callActivity,
    )).toEqual([]);
    expect(validateMappingReferences(
      { source: 'eligible', target: 'parentOutput' }, 'output', rootElement, childIo, callActivity,
    )).toEqual([]);

    const missingInputSetRef = withProcessIo.replace(
      '<bpmn:dataInputRefs>parentInput</bpmn:dataInputRefs>',
      '<bpmn:dataInputRefs>otherInput</bpmn:dataInputRefs>',
    );
    const invalid = await importBpmn(missingInputSetRef);
    expect(validateMappingReferences(
      { source: 'parentInput', target: 'patientName' },
      'input',
      invalid.rootElement,
      childIo,
      invalid.callActivity,
    )).toContain('Parent process data input must be declared in an inputSet.');

    const missingOutputSetRef = withProcessIo.replace(
      '<bpmn:dataOutputRefs>parentOutput</bpmn:dataOutputRefs>',
      '<bpmn:dataOutputRefs>otherOutput</bpmn:dataOutputRefs>',
    );
    const invalidOutput = await importBpmn(missingOutputSetRef);
    expect(validateMappingReferences(
      { source: 'eligible', target: 'parentOutput' },
      'output',
      invalidOutput.rootElement,
      childIo,
      invalidOutput.callActivity,
    )).toContain('Parent process data output must be declared in an outputSet.');

    expect(validateMappingReferences(
      { source: 'eligible', target: 'parentInput' },
      'output',
      rootElement,
      childIo,
      callActivity,
    )).toContain('Parent output must be a property, data object reference, or process data output.');
    expect(validateMappingReferences(
      { source: 'parentOutput', target: 'patientName' },
      'input',
      rootElement,
      childIo,
      callActivity,
    )).toContain('Parent input must be a property, data object reference, or process data input.');
  });

  it('rejects called-process data items that are not members of exactly one I/O set', () => {
    expect(validateProcessIoSetMembership(
      [{ id: 'input', name: 'patientName' }],
      [],
      'input',
    )).toBe('Called process must declare exactly one inputSet for these mappings.');
    expect(validateProcessIoSetMembership(
      [{ id: 'output', name: 'decision' }],
      [{ refs: [] }],
      'output',
    )).toBe('Called process outputSet does not include every declared data output.');
    expect(validateProcessIoSetMembership(
      [{ id: 'input', name: 'patientName' }],
      [{ refs: ['input'] }, { refs: ['input'] }],
      'input',
    )).toBe('Called process must declare exactly one inputSet for these mappings.');
    expect(validateProcessIoSetMembership(
      [{ id: 'input', name: 'patientName' }],
      [{ refs: ['input', 'staleInput'] }],
      'input',
    )).toBe('Called process inputSet references an undeclared data input.');
    expect(validateProcessIoSetMembership(
      [{ id: 'input', name: 'patientName' }, { id: 'input', name: 'otherName' }],
      [{ refs: ['input'] }],
      'input',
    )).toBe('Called process has duplicate data input IDs.');
  });

  it('blocks a mapping when the called-process declaration is outside its I/O set', async () => {
    const { rootElement, callActivity } = await importBpmn(BPMN);
    expect(validateMappingReferences(
      { source: 'customerName', target: 'patientName' },
      'input',
      rootElement,
      {
        ...childIo,
        inputSetError: 'Called process inputSet does not include every declared data input.',
      },
      callActivity,
    )).toContain('Called process inputSet does not include every declared data input.');
  });

  it.each([
    ['input' as const, { source: 'customerName', target: 'patientName' }, 'inputs'],
    ['output' as const, { source: 'eligible', target: 'decision' }, 'outputs'],
  ])('rejects ambiguous called-process %s declarations', async (direction, mapping, property) => {
    const { rootElement, callActivity } = await importBpmn(BPMN);
    const processIo = {
      ...childIo,
      [property]: [
        ...(childIo as any)[property],
        { id: `${property}_duplicate`, name: direction === 'input' ? 'patientName' : 'eligible' },
      ],
    };

    expect(validateMappingReferences(
      mapping,
      direction,
      rootElement,
      processIo,
      callActivity,
    )).toContain(direction === 'input'
      ? 'Child input "patientName" is ambiguous in the called process.'
      : 'Child output "eligible" is ambiguous in the called process.');
  });
});
