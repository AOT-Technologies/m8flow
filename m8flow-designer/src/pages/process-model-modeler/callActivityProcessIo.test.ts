// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import { validateMappingReferences } from 'm8flow-bpmn/lib/features/callActivityDataMappingModel';
import { parseCallActivityProcessIo } from './callActivityProcessIo';

const BPMN = `<?xml version="1.0"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Child_Process">
    <bpmn:ioSpecification>
      <bpmn:dataInput id="input_id" name="patientName" />
      <bpmn:dataOutput id="output_id" name="decision" />
      <bpmn:inputSet id="input_set"><bpmn:dataInputRefs>input_id</bpmn:dataInputRefs></bpmn:inputSet>
      <bpmn:outputSet id="output_set"><bpmn:dataOutputRefs>output_id</bpmn:dataOutputRefs></bpmn:outputSet>
    </bpmn:ioSpecification>
  </bpmn:process>
</bpmn:definitions>`;

describe('parseCallActivityProcessIo', () => {
  it('reads declarations from the requested process only', () => {
    expect(parseCallActivityProcessIo(BPMN, 'Child_Process')).toEqual({
      inputs: [{ id: 'input_id', name: 'patientName' }],
      outputs: [{ id: 'output_id', name: 'decision' }],
      inputSetError: null,
      outputSetError: null,
    });
  });

  it('reports a declared child input that is not included in its inputSet', () => {
    const xml = BPMN.replace(
      '<bpmn:dataInputRefs>input_id</bpmn:dataInputRefs>',
      '<bpmn:dataInputRefs>other_input</bpmn:dataInputRefs>',
    );

    expect(parseCallActivityProcessIo(xml, 'Child_Process')).toMatchObject({
      inputs: [{ id: 'input_id', name: 'patientName' }],
      inputSetError: 'Called process inputSet references an undeclared data input.',
    });
  });

  it('reports missing, duplicate, or incomplete child I/O sets', () => {
    const noOutputSet = BPMN.replace(
      '<bpmn:outputSet id="output_set"><bpmn:dataOutputRefs>output_id</bpmn:dataOutputRefs></bpmn:outputSet>',
      '',
    );
    expect(parseCallActivityProcessIo(noOutputSet, 'Child_Process').outputSetError)
      .toBe('Called process must declare exactly one outputSet for these mappings.');

    const duplicateInputSet = BPMN.replace(
      '<bpmn:inputSet id="input_set"><bpmn:dataInputRefs>input_id</bpmn:dataInputRefs></bpmn:inputSet>',
      '<bpmn:inputSet id="input_set"><bpmn:dataInputRefs>input_id</bpmn:dataInputRefs></bpmn:inputSet>' +
        '<bpmn:inputSet id="input_set_2"><bpmn:dataInputRefs>input_id</bpmn:dataInputRefs></bpmn:inputSet>',
    );
    expect(parseCallActivityProcessIo(duplicateInputSet, 'Child_Process').inputSetError)
      .toBe('Called process must declare exactly one inputSet for these mappings.');

    const missingOutputReference = BPMN.replace(
      '<bpmn:dataOutputRefs>output_id</bpmn:dataOutputRefs>',
      '<bpmn:dataOutputRefs />',
    );
    expect(parseCallActivityProcessIo(missingOutputReference, 'Child_Process').outputSetError)
      .toBe('Called process outputSet does not include every declared data output.');
  });

  it.each([
    [
      'input' as const,
      'inputSet',
      '<bpmn:dataInputRefs>input_id</bpmn:dataInputRefs>',
      '<bpmn:dataInputRefs>missing_input</bpmn:dataInputRefs>',
      { source: 'customerName', target: 'patientName' },
    ],
    [
      'output' as const,
      'outputSet',
      '<bpmn:dataOutputRefs>output_id</bpmn:dataOutputRefs>',
      '<bpmn:dataOutputRefs>missing_output</bpmn:dataOutputRefs>',
      { source: 'decision', target: 'result' },
    ],
  ])(
    'passes called-process %s-set errors into mapping validation',
    (direction, setName, reference, invalidReference, mapping) => {
    const xml = BPMN.replace(reference, invalidReference);
    const processIo = parseCallActivityProcessIo(xml, 'Child_Process');
    const parentProcess = { $type: 'bpmn:Process', flowElements: [] as any[] };
    const callActivity = { $type: 'bpmn:CallActivity', $parent: parentProcess };
    const parentProperty = { id: 'customerName', $type: 'bpmn:Property', $parent: parentProcess };
    parentProcess.flowElements.push(parentProperty);
    const definitions = { rootElements: [parentProcess] };

    expect(validateMappingReferences(
      mapping,
      direction,
      definitions,
      processIo,
      callActivity,
    )).toContain(`Called process ${setName} references an undeclared data ${direction}.`);
    },
  );

  it('throws an actionable error when the called process cannot be resolved', () => {
    expect(() => parseCallActivityProcessIo(BPMN, 'Missing_Process')).toThrow(
      'The BPMN file does not contain process "Missing_Process".',
    );
  });

  it('rejects malformed BPMN XML', () => {
    expect(() => parseCallActivityProcessIo('<bpmn:definitions>', 'Child_Process')).toThrow(
      'The called process BPMN file could not be parsed.',
    );
  });
});
