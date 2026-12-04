/** BPMN moddle helpers for Call Activity data-association mappings. */

export type CallActivityProcessIo = {
  inputs: { id: string; name: string }[];
  outputs: { id: string; name: string }[];
};

export type MappingDraft = { source: string; target: string };

export function associationMappings(element: any, direction: 'input' | 'output'): MappingDraft[] {
  const businessObject = element.businessObject;
  const associations = direction === 'input'
    ? businessObject.dataInputAssociations ?? []
    : businessObject.dataOutputAssociations ?? [];

  return associations.flatMap((association: any) => {
    const sources = association.sourceRef ?? [];
    const source = sources[0];
    const target = association.targetRef;
    // Keep complex BPMN associations untouched. This first UI supports a
    // single source and target, which is the runtime-supported mapping subset.
    if (!source || !target || sources.length !== 1) return [];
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

/** Return reference validation errors for one mapping row. Parent references
 * must resolve in this BPMN file; child references must still be declared by
 * the called process. This also identifies stale mappings loaded from XML. */
export function validateMappingReferences(
  mapping: MappingDraft,
  direction: 'input' | 'output',
  definitions: any,
  processIo: CallActivityProcessIo | null,
): string[] {
  const errors: string[] = [];
  if (!mapping.source.trim() || !mapping.target.trim()) {
    errors.push('Both mapping references are required.');
    return errors;
  }

  if (direction === 'input') {
    if (!findElementById(definitions, mapping.source.trim())) {
      errors.push(`Parent input "${mapping.source}" does not exist in this BPMN file.`);
    }
    if (!processIo?.inputs.some((item) => item.name === mapping.target.trim())) {
      errors.push(`Child input "${mapping.target}" is not declared by the called process.`);
    }
  } else {
    if (!processIo?.outputs.some((item) => item.name === mapping.source.trim())) {
      errors.push(`Child output "${mapping.source}" is not declared by the called process.`);
    }
    if (!findElementById(definitions, mapping.target.trim())) {
      errors.push(`Parent output "${mapping.target}" does not exist in this BPMN file.`);
    }
  }
  return errors;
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
  const isSimpleAssociation = (association: any) =>
    (association.sourceRef ?? []).length === 1 && Boolean(association.targetRef);
  const preserved = currentAssociations.filter((association: any) => !isSimpleAssociation(association));
  const associationObjects: any[] = [...preserved];
  const nextDataObjects: any[] = [];
  for (const mapping of mappings) {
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
  const oldAssociatedIds = new Set(currentAssociations.filter(isSimpleAssociation).map((association: any) =>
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

  // Keep the whole save as one undoable/redoable action. The properties
  // panel's multi-command handler executes the nested moddle updates through
  // the command stack and emits one coherent history change.
  commandStack.execute('properties-panel.multi-command-executor', {
    commands: [
      {
        cmd: 'element.updateModdleProperties',
        context: { element, moddleElement: ioSet, properties: setProperties },
      },
      {
        cmd: 'element.updateModdleProperties',
        context: { element, moddleElement: ioSpecification, properties: ioProperties },
      },
      {
        cmd: 'element.updateModdleProperties',
        context: {
          element,
          moddleElement: businessObject,
          properties: {
            ioSpecification,
            [associationsProperty]: associationObjects,
          },
        },
      },
    ],
  });
}
