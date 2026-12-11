// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { validateProcessIoSetMembership } from 'm8flow-bpmn/lib/features/callActivityDataMappingModel';

export type CallActivityProcessIo = {
  inputs: { id: string; name: string }[];
  outputs: { id: string; name: string }[];
  inputSetError?: string | null;
  outputSetError?: string | null;
};

const BPMN_MODEL_NS = 'http://www.omg.org/spec/BPMN/20100524/MODEL';

/** Read the declared process inputs/outputs from one process in a BPMN file. */
export function parseCallActivityProcessIo(xml: string, processId: string): CallActivityProcessIo {
  const document = new DOMParser().parseFromString(xml, 'application/xml');
  if (document.querySelector('parsererror')) {
    throw new Error('The called process BPMN file could not be parsed.');
  }

  const process = Array.from(document.getElementsByTagNameNS(BPMN_MODEL_NS, 'process'))
    .find((candidate) => candidate.getAttribute('id') === processId);
  if (!process) {
    throw new Error(`The BPMN file does not contain process "${processId}".`);
  }

  const ioSpecification = Array.from(process.children)
    .find((child) => child.namespaceURI === BPMN_MODEL_NS && child.localName === 'ioSpecification');
  const readDeclarations = (localName: 'dataInput' | 'dataOutput') =>
    ioSpecification
      ? Array.from(ioSpecification.children)
        .filter((child) => child.namespaceURI === BPMN_MODEL_NS && child.localName === localName)
        .map((child) => ({
          id: child.getAttribute('id') ?? '',
          name: child.getAttribute('name')?.trim() ?? '',
        }))
      : [];

  const inputs = readDeclarations('dataInput');
  const outputs = readDeclarations('dataOutput');
  const readSets = (localName: 'inputSet' | 'outputSet', refsName: 'dataInputRefs' | 'dataOutputRefs') =>
    ioSpecification
      ? Array.from(ioSpecification.children)
        .filter((child) => child.namespaceURI === BPMN_MODEL_NS && child.localName === localName)
        .map((set) => ({
          refs: Array.from(set.children)
            .filter((reference) => reference.namespaceURI === BPMN_MODEL_NS && reference.localName === refsName)
            .flatMap((reference) => (reference.textContent ?? '').trim().split(/\s+/).filter(Boolean)),
        }))
      : [];
  const inputSets = readSets('inputSet', 'dataInputRefs');
  const outputSets = readSets('outputSet', 'dataOutputRefs');

  return {
    inputs: inputs.filter((declaration) => declaration.id && declaration.name),
    outputs: outputs.filter((declaration) => declaration.id && declaration.name),
    inputSetError: validateProcessIoSetMembership(inputs, inputSets, 'input'),
    outputSetError: validateProcessIoSetMembership(outputs, outputSets, 'output'),
  };
}
