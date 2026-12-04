import { describe, expect, it } from 'vitest';

import { parseCallActivityProcessIo } from './callActivityProcessIo';

const BPMN = `<?xml version="1.0"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">
  <bpmn:process id="Child_Process">
    <bpmn:ioSpecification>
      <bpmn:dataInput id="input_id" name="patientName" />
      <bpmn:dataOutput id="output_id" name="decision" />
    </bpmn:ioSpecification>
  </bpmn:process>
</bpmn:definitions>`;

describe('parseCallActivityProcessIo', () => {
  it('reads declarations from the requested process only', () => {
    expect(parseCallActivityProcessIo(BPMN, 'Child_Process')).toEqual({
      inputs: [{ id: 'input_id', name: 'patientName' }],
      outputs: [{ id: 'output_id', name: 'decision' }],
    });
  });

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
