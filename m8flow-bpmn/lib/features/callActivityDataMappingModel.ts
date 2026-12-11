// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

/** BPMN moddle helpers for Call Activity data-association mappings. */

export type CallActivityProcessIo = {
  inputs: { id: string; name: string }[];
  outputs: { id: string; name: string }[];
  inputSetError?: string | null;
  outputSetError?: string | null;
};

export type MappingDraft = { source: string; target: string };

export type ProcessIoSet = { refs: string[] };

function isEditableSimpleAssociation(association: any): boolean {
  return (association.sourceRef ?? []).length === 1
    && Boolean(association.targetRef)
    && !(association.assignment ?? []).length
    && !association.transformation;
}

export function validateProcessIoSetMembership(
  items: { id: string; name: string }[],
  sets: ProcessIoSet[],
  direction: 'input' | 'output',
): string | null {
  if (items.length === 0) return null;

  const itemLabel = direction === 'input' ? 'input' : 'output';
  const setLabel = direction === 'input' ? 'inputSet' : 'outputSet';
  if (items.some((item) => !item.id.trim() || !item.name.trim())) {
    return `Called process has a ${itemLabel} declaration without an ID or name.`;
  }
  if (new Set(items.map((item) => item.id)).size !== items.length) {
    return `Called process has duplicate data ${itemLabel} IDs.`;
  }
  if (sets.length !== 1) {
    return `Called process must declare exactly one ${setLabel} for these mappings.`;
  }

  const itemIds = new Set(items.map((item) => item.id));
  const referencedIds = new Set(sets[0].refs);
  const unknownReferences = [...referencedIds].filter((id) => !itemIds.has(id));
  if (unknownReferences.length > 0) {
    return `Called process ${setLabel} references an undeclared data ${itemLabel}.`;
  }
  const missingItems = items.filter((item) => !referencedIds.has(item.id));
  if (missingItems.length > 0) {
    return `Called process ${setLabel} does not include every declared data ${itemLabel}.`;
  }
  return null;
}

function normalizeMapping(mapping: MappingDraft): MappingDraft {
  return {
    source: mapping.source.trim(),
    target: mapping.target.trim(),
  };
}

export function associationMappings(element: any, direction: 'input' | 'output'): MappingDraft[] {
  const businessObject = element.businessObject;
  const associations = direction === 'input'
    ? businessObject.dataInputAssociations ?? []
    : businessObject.dataOutputAssociations ?? [];

  return associations.flatMap((association: any) => {
    const sources = association.sourceRef ?? [];
    const source = sources[0];
    const target = association.targetRef;
    // Keep associations with assignments or transformations untouched. The
    // editor only supports plain one-to-one mappings and must not discard the
    // additional BPMN execution logic when the user saves another row.
    if (!isEditableSimpleAssociation(association) || !source || !target) return [];
    return direction === 'input'
      ? [{ source: source.id ?? '', target: target.name ?? '' }]
      : [{ source: source.name ?? '', target: target.id ?? '' }];
  });
}

function findElementById(definitions: any, id: string): any | undefined {
  if (!id) return undefined;
  const visited = new Set<any>();
  const visit = (value: any): any | undefined => {
    if (!value || typeof value !== 'object' || visited.has(value)) return undefined;
    visited.add(value);
    if (value.id === id) return value;
    for (const [key, child] of Object.entries(value)) {
      if (key.startsWith('$') || key === 'parent') continue;
      if (Array.isArray(child)) {
        for (const item of child) {
          const match = visit(item);
          if (match) return match;
        }
      } else {
        const match = visit(child);
        if (match) return match;
      }
    }
    return undefined;
  };
  return visit(definitions);
}

function findOwningProcess(element: any): any | undefined {
  let current = element;
  while (current && current.$type !== 'bpmn:Process') current = current.$parent;
  return current;
}

function parentDataReferenceError(
  element: any,
  direction: 'input' | 'output',
  callActivity: any,
  referenceId: string,
): string | null {
  const ref = direction === 'input' ? 'Parent input' : 'Parent output';
  if (!element) return `${ref} "${referenceId}" does not exist in this BPMN file.`;

  const callProcess = findOwningProcess(callActivity);
  if (!callProcess || findOwningProcess(element) !== callProcess) {
    return `${ref} must belong to the process containing this Call Activity.`;
  }

  if (element.$type === 'bpmn:Property' || element.$type === 'bpmn:DataObjectReference') {
    if (element.$type === 'bpmn:DataObjectReference') {
      const referencedObjectId = element.dataObjectRef?.id ?? element.dataObjectRef;
      const declaredObjects = [
        ...(callProcess.dataObjects ?? []),
        ...(callProcess.flowElements ?? []).filter((item: any) => item.$type === 'bpmn:DataObject'),
      ];
      if (!declaredObjects.some((item: any) => item.id === referencedObjectId)) {
        return `${ref} references a data object that is not declared in the parent process.`;
      }
    }
    return null;
  }

  if (element.$type === 'bpmn:DataInput' || element.$type === 'bpmn:DataOutput') {
    const expectedType = direction === 'input' ? 'bpmn:DataInput' : 'bpmn:DataOutput';
    if (element.$type !== expectedType) {
      return direction === 'input'
        ? 'Parent input must be a property, data object reference, or process data input.'
        : 'Parent output must be a property, data object reference, or process data output.';
    }

    const ioSpecification = callProcess.ioSpecification;
    const setProperty = direction === 'input' ? 'inputSets' : 'outputSets';
    const refsProperty = direction === 'input' ? 'dataInputRefs' : 'dataOutputRefs';
    const sets = ioSpecification?.[setProperty] ?? [];
    const isDeclared = (ioSpecification?.[direction === 'input' ? 'dataInputs' : 'dataOutputs'] ?? [])
      .some((item: any) => item.id === element.id);
    const isInSet = sets.some((set: any) =>
      (set[refsProperty] ?? []).some((item: any) => (item.id ?? item) === element.id),
    );
    if (isDeclared && isInSet) return null;
    return direction === 'input'
      ? 'Parent process data input must be declared in an inputSet.'
      : 'Parent process data output must be declared in an outputSet.';
  }

  if (element.$type === 'bpmn:DataStoreReference') {
    return `${ref} cannot be a data-store reference.`;
  }

  return direction === 'input'
    ? 'Parent input must be a property, data object reference, or process data input.'
    : 'Parent output must be a property, data object reference, or process data output.';
}

/** Return reference validation errors for one mapping row. Parent references
 * must resolve in this BPMN file; child references must still be declared by
 * the called process. This also identifies stale mappings loaded from XML. */
export function validateMappingReferences(
  mapping: MappingDraft,
  direction: 'input' | 'output',
  definitions: any,
  processIo: CallActivityProcessIo | null,
  callActivity: any,
): string[] {
  const normalized = normalizeMapping(mapping);
  const errors: string[] = [];
  if (!normalized.source || !normalized.target) {
    errors.push('Both mapping references are required.');
    return errors;
  }

  if (direction === 'input') {
    const parentInput = findElementById(definitions, normalized.source);
    const parentInputError = parentDataReferenceError(
      parentInput, direction, callActivity, normalized.source,
    );
    if (parentInputError) errors.push(parentInputError);
    if (processIo?.inputSetError) errors.push(processIo.inputSetError);
    const childInputs = processIo?.inputs.filter((item) => item.name === normalized.target) ?? [];
    if (childInputs.length === 0) {
      errors.push(`Child input "${normalized.target}" is not declared by the called process.`);
    } else if (childInputs.length > 1) {
      errors.push(`Child input "${normalized.target}" is ambiguous in the called process.`);
    }
  } else {
    if (processIo?.outputSetError) errors.push(processIo.outputSetError);
    const childOutputs = processIo?.outputs.filter((item) => item.name === normalized.source) ?? [];
    if (childOutputs.length === 0) {
      errors.push(`Child output "${normalized.source}" is not declared by the called process.`);
    } else if (childOutputs.length > 1) {
      errors.push(`Child output "${normalized.source}" is ambiguous in the called process.`);
    }
    const parentOutput = findElementById(definitions, normalized.target);
    const parentOutputError = parentDataReferenceError(
      parentOutput, direction, callActivity, normalized.target,
    );
    if (parentOutputError) errors.push(parentOutputError);
  }
  return errors;
}

/** Remove one mapping and persist the remaining valid rows. A null result means
 * there are no unsaved drafts; an array result keeps incomplete/invalid rows
 * editable until they can be saved. */
export function removeMapping(
  element: any,
  direction: 'input' | 'output',
  mappings: MappingDraft[],
  index: number,
  definitions: any,
  processIo: CallActivityProcessIo | null,
  moddle: any,
  commandStack: any,
): MappingDraft[] | null {
  const next = mappings.filter((_item, mappingIndex) => mappingIndex !== index);
  if (next.length === 0) {
    writeMappings(element, direction, [], moddle, commandStack);
    return null;
  }

  const canPersist = next.every((item) => item.source.trim() && item.target.trim())
    && next.every((item) =>
      validateMappingReferences(item, direction, definitions, processIo, element.businessObject).length === 0,
    );
  if (canPersist) {
    writeMappings(element, direction, next, moddle, commandStack);
    return null;
  }

  return next;
}

function nextId(moddle: any, prefix: string): string {
  return moddle.ids?.nextPrefixed?.(prefix) ?? `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

export function writeMappings(
  element: any,
  direction: 'input' | 'output',
  mappings: MappingDraft[],
  moddle: any,
  commandStack: any,
): void {
  const businessObject = element.businessObject;
  const definitions = businessObject.$parent?.$parent;
  if (!businessObject.ioSpecification && mappings.length === 0) return;
  const ioSpecification = businessObject.ioSpecification ?? moddle.create('bpmn:InputOutputSpecification');
  ioSpecification.$parent = businessObject;
  const associationsProperty = direction === 'input' ? 'dataInputAssociations' : 'dataOutputAssociations';
  const currentAssociations = businessObject[associationsProperty] ?? [];

  // Preserve associations this panel cannot represent, including multi-source
  // associations, rather than silently deleting XML authored elsewhere.
  const preserved = currentAssociations.filter((association: any) =>
    !isEditableSimpleAssociation(association),
  );
  const associationObjects: any[] = [...preserved];
  const nextDataObjects: any[] = [];
  for (const draft of mappings) {
    // Validation accepts surrounding whitespace, so normalize before lookup
    // and serialization as well. Otherwise a valid edit can be skipped here
    // after its previous simple association has been removed above.
    const mapping = normalizeMapping(draft);
    const source = direction === 'input'
      ? findElementById(definitions, mapping.source)
      : undefined;
    const target = direction === 'output'
      ? findElementById(definitions, mapping.target)
      : undefined;
    if ((direction === 'input' && !source) || (direction === 'output' && !target)) continue;

    if (direction === 'input') {
      const dataInput = moddle.create('bpmn:DataInput', {
        id: nextId(moddle, 'CallActivityInput'),
        name: mapping.target,
      });
      dataInput.$parent = ioSpecification;
      nextDataObjects.push(dataInput);
      associationObjects.push(moddle.create('bpmn:DataInputAssociation', {
        id: nextId(moddle, 'CallActivityInputAssociation'),
        sourceRef: [source],
        targetRef: dataInput,
      }));
    } else {
      const dataOutput = moddle.create('bpmn:DataOutput', {
        id: nextId(moddle, 'CallActivityOutput'),
        name: mapping.source,
      });
      dataOutput.$parent = ioSpecification;
      nextDataObjects.push(dataOutput);
      associationObjects.push(moddle.create('bpmn:DataOutputAssociation', {
        id: nextId(moddle, 'CallActivityOutputAssociation'),
        sourceRef: [dataOutput],
        targetRef: target,
      }));
    }
  }
  associationObjects.forEach((association) => { association.$parent = businessObject; });

  const dataProperty = direction === 'input' ? 'dataInputs' : 'dataOutputs';
  const setProperty = direction === 'input' ? 'inputSets' : 'outputSets';
  const refsProperty = direction === 'input' ? 'dataInputRefs' : 'dataOutputRefs';
  const oldAssociatedIds = new Set(currentAssociations.filter(isEditableSimpleAssociation).map((association: any) =>
    (direction === 'input' ? association.targetRef : association.sourceRef?.[0])?.id,
  ).filter(Boolean));
  const oldDataObjects = ioSpecification[dataProperty] ?? [];
  const retainedDataObjects = oldDataObjects.filter((item: any) => !oldAssociatedIds.has(item.id));
  const dataObjects = [...retainedDataObjects, ...nextDataObjects];
  const existingSets = ioSpecification[setProperty] ?? [];
  const refs = dataObjects;
  const ioSet = existingSets[0] ?? moddle.create(direction === 'input' ? 'bpmn:InputSet' : 'bpmn:OutputSet');
  ioSet.$parent = ioSpecification;
  dataObjects.forEach((dataObject) => { dataObject.$parent = ioSpecification; });
  const updatedSets = existingSets.length ? [...existingSets] : [ioSet];
  const setProperties = { [refsProperty]: refs };
  const ioProperties = { [dataProperty]: dataObjects, [setProperty]: updatedSets };

  // Use the modeler's registered moddle-update command for every mutation.
  // The properties-panel package does not register a multi-command executor;
  // using that name makes the save action throw before changes reach the BPMN.
  // Keeping each update on the command stack still supports undo/redo.
  for (const [moddleElement, properties] of [
    [ioSet, setProperties],
    [ioSpecification, ioProperties],
    [businessObject, {
      ioSpecification,
      [associationsProperty]: associationObjects,
    }],
  ] as [any, Record<string, any>][]) {
    commandStack.execute('element.updateModdleProperties', {
      element,
      moddleElement,
      properties,
    });
  }
}
