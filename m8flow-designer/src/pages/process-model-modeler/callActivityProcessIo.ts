export type CallActivityProcessIo = {
  inputs: { id: string; name: string }[];
  outputs: { id: string; name: string }[];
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
        .filter((declaration) => declaration.name.length > 0)
      : [];

  return { inputs: readDeclarations('dataInput'), outputs: readDeclarations('dataOutput') };
}
