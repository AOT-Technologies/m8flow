// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

/** Simple BPMN data-association controls for Call Activities.
 *
 * Mappings are authored as standard BPMN ioSpecification and data-association
 * elements. The panel intentionally supports one source and one target per
 * association; more complex associations remain in the BPMN and are not
 * rewritten by this editor.
 */
import { h } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import { is } from 'bpmn-js/lib/util/ModelUtil';
// @ts-expect-error missing type declarations
import { ListGroup } from '@bpmn-io/properties-panel';
// @ts-expect-error missing type declarations
import { useService } from 'bpmn-js-properties-panel';
import { insertGroupAfter } from './propertiesPanelGroups';
import {
  CALL_ACTIVITY_PROCESS_IO_REQUESTED,
  CALL_ACTIVITY_PROCESS_IO_RETURNED,
} from './callActivityDataMappingEvents';
import {
  associationMappings,
  validateMappingReferences,
  validateProcessIoSetMembership,
  writeMappings,
  type CallActivityProcessIo,
  type MappingDraft,
} from './callActivityDataMappingModel';

export {
  associationMappings,
  validateMappingReferences,
  validateProcessIoSetMembership,
  writeMappings,
} from './callActivityDataMappingModel';
export type { CallActivityProcessIo, MappingDraft, ProcessIoSet } from './callActivityDataMappingModel';

const LOW_PRIORITY = 500;
const CALLED_ELEMENT_GROUP_ID = 'called_element';
export { CALL_ACTIVITY_PROCESS_IO_REQUESTED, CALL_ACTIVITY_PROCESS_IO_RETURNED };

function MappingField(props: any) {
  const { field, index, mapping, onUpdate, label, childOptions, childField, processIo, translate } = props;
  const isChildField = field === childField;
  if (isChildField) {
    const currentValue = mapping[field];
    const hasCurrentOption = childOptions.some((option: any) => option.name === currentValue);
    return h('label', { class: 'bio-properties-panel-label' }, label,
      h('select', {
        class: 'bio-properties-panel-input',
        value: currentValue,
        disabled: processIo === null,
        onChange: (event: any) => onUpdate(index, field, event.currentTarget.value),
        'aria-label': `${label} ${index + 1}`,
      },
      h('option', { value: '' }, processIo === null ? translate('Loading called process…') : translate('Select a declared value')),
      !hasCurrentOption && currentValue ? h('option', { value: currentValue }, `${currentValue} (${translate('not declared')})`) : null,
      childOptions.map((option: any) => h('option', { value: option.name, key: option.id || option.name }, option.name)),
      ),
    );
  }
  return h('label', { class: 'bio-properties-panel-label' }, label,
    h('input', {
      class: 'bio-properties-panel-input',
      value: mapping[field],
      onInput: (event: any) => onUpdate(index, field, event.currentTarget.value),
      'aria-label': `${label} ${index + 1}`,
    }),
  );
}

function MappingList(props: any) {
  const { element, direction, moddle, commandStack, translate } = props;
  const [drafts, setDrafts] = useState<MappingDraft[] | null>(null);
  const [processIo, setProcessIo] = useState<CallActivityProcessIo | null>(null);
  const [ioError, setIoError] = useState<string | null>(null);
  const mappings = drafts ?? associationMappings(element, direction);
  const definitions = element.businessObject.$parent?.$parent;
  const processId = element.businessObject.calledElement ?? '';
  const elementId = element.businessObject.id;
  const eventBus = useService('eventBus');
  const sourceLabel = direction === 'input' ? translate('Parent value ID') : translate('Child output name');
  const targetLabel = direction === 'input' ? translate('Child input name') : translate('Parent value ID');

  useEffect(() => {
    let active = true;
    setProcessIo(null);
    setIoError(null);
    if (!processId) return () => { active = false; };

    const localProcess = definitions?.rootElements?.find((root: any) =>
      root.$type === 'bpmn:Process' && root.id === processId,
    );
    const localIo = localProcess?.ioSpecification;
    if (localProcess) {
      const inputDeclarations = (localIo?.dataInputs ?? []).map((item: any) => ({
        id: item.id ?? '',
        name: item.name?.trim() ?? '',
      }));
      const outputDeclarations = (localIo?.dataOutputs ?? []).map((item: any) => ({
        id: item.id ?? '',
        name: item.name?.trim() ?? '',
      }));
      const inputSets = (localIo?.inputSets ?? []).map((set: any) => ({
        refs: (set.dataInputRefs ?? []).map((item: any) => item.id ?? item).filter(Boolean),
      }));
      const outputSets = (localIo?.outputSets ?? []).map((set: any) => ({
        refs: (set.dataOutputRefs ?? []).map((item: any) => item.id ?? item).filter(Boolean),
      }));
      setProcessIo({
        inputs: inputDeclarations.filter((item: any) => item.id && item.name),
        outputs: outputDeclarations.filter((item: any) => item.id && item.name),
        inputSetError: validateProcessIoSetMembership(
          inputDeclarations, inputSets, 'input',
        ),
        outputSetError: validateProcessIoSetMembership(
          outputDeclarations, outputSets, 'output',
        ),
      });
      return () => { active = false; };
    }

    const requestId = `${elementId}:${direction}:${Date.now()}:${Math.random()}`;
    const onReturned = (event: any) => {
      if (event.requestId !== requestId || !active) return;
      if (event.error) setIoError(event.error);
      else setProcessIo(event.processIo ?? { inputs: [], outputs: [] });
    };
    eventBus.on(CALL_ACTIVITY_PROCESS_IO_RETURNED, onReturned);
    eventBus.fire(CALL_ACTIVITY_PROCESS_IO_REQUESTED, { requestId, processId });
    return () => {
      active = false;
      eventBus.off(CALL_ACTIVITY_PROCESS_IO_RETURNED, onReturned);
    };
  }, [definitions, direction, elementId, eventBus, processId]);

  const childOptions = direction === 'input' ? processIo?.inputs ?? [] : processIo?.outputs ?? [];
  const childSetError = direction === 'input'
    ? processIo?.inputSetError
    : processIo?.outputSetError;
  const childField = direction === 'input' ? 'target' : 'source';
  const update = (index: number, field: 'source' | 'target', value: string) => {
    setDrafts(mappings.map((mapping, mappingIndex) =>
      mappingIndex === index ? { ...mapping, [field]: value } : mapping,
    ));
  };
  const mappingErrors = mappings.flatMap((mapping) =>
    validateMappingReferences(mapping, direction, definitions, processIo, element.businessObject),
  );
  const canSave = mappings.length > 0 && mappingErrors.length === 0;
  const save = () => {
    if (!canSave) return;
    writeMappings(element, direction, mappings, moddle, commandStack);
    setDrafts(null);
  };
  const remove = (index: number) => (event: any) => {
    event?.stopPropagation?.();
    const next = mappings.filter((_item, mappingIndex) => mappingIndex !== index);
    if (drafts === null || next.length === 0) {
      writeMappings(element, direction, [], moddle, commandStack);
      setDrafts(null);
    } else if (next.length && next.every((item) => item.source.trim() && item.target.trim()) && next.every((item) =>
      validateMappingReferences(item, direction, definitions, processIo, element.businessObject).length === 0,
    )) {
      writeMappings(element, direction, next, moddle, commandStack);
      setDrafts(null);
    } else {
      setDrafts(next);
    }
  };

  const items = mappings.map((mapping, index) => {
    const summary = direction === 'input'
      ? `${mapping.source || translate('Parent value')} → ${mapping.target || translate('Child input')}`
      : `${mapping.source || translate('Child output')} → ${mapping.target || translate('Parent value')}`;
    return {
      id: `${direction}-mapping-${index}`,
      label: summary,
      autoOpen: drafts !== null && index === mappings.length - 1,
      remove: remove(index),
      entries: [
        { id: `${direction}-mapping-source-${index}`, component: MappingField, element, field: 'source', index, mapping, onUpdate: update, label: sourceLabel, childOptions, childField, processIo, translate },
        { id: `${direction}-mapping-target-${index}`, component: MappingField, element, field: 'target', index, mapping, onUpdate: update, label: targetLabel, childOptions, childField, processIo, translate },
      ],
    };
  });

  const canAdd = Boolean(processId && processIo && childOptions.length > 0 && !childSetError);
  return h('div', { class: 'm8flow-call-mapping-list' },
    h(ListGroup, {
      id: `call_activity_${direction}_mappings`,
      element,
      items,
      label: translate(direction === 'input' ? 'Input mappings' : 'Output mappings'),
      shouldOpen: true,
      translate,
      add: canAdd ? (event: any) => {
        event?.stopPropagation?.();
        setDrafts([...mappings, { source: '', target: '' }]);
      } : undefined,
    }),
    ioError ? h('p', { class: 'bio-properties-panel-description', role: 'alert' }, ioError) : null,
    childSetError && mappings.length === 0
      ? h('p', { class: 'bio-properties-panel-description', role: 'alert' }, childSetError)
      : null,
    !processId ? h('p', { class: 'bio-properties-panel-description' }, translate('Select a called process to configure mappings.')) : null,
    processIo && childOptions.length === 0
      ? h('p', { class: 'bio-properties-panel-description' }, translate('The called process has no declared values for this mapping direction.'))
      : null,
    drafts !== null && canSave
      ? h('button', {
        type: 'button',
        class: 'bio-properties-panel-button spiffworkflow-properties-panel-button',
        onClick: save,
      }, translate('Save mappings'))
      : null,
    mappings.length > 0 && mappingErrors.length > 0
      ? h('p', { class: 'bio-properties-panel-description', role: 'alert' }, mappingErrors.join(' '))
      : null,
  );
}

function createMappingGroup(element: any, translate: any, moddle: any, commandStack: any) {
  return {
    id: 'call_activity_data_mappings',
    label: translate('Input/Output mappings'),
    entries: [
      {
        id: 'call_activity_input_mappings',
        element,
        direction: 'input',
        moddle,
        commandStack,
        translate,
        component: MappingList,
      },
      {
        id: 'call_activity_output_mappings',
        element,
        direction: 'output',
        moddle,
        commandStack,
        translate,
        component: MappingList,
      },
    ],
  };
}

export function CallActivityDataMappingsProvider(this: any, propertiesPanel: any, translate: any, moddle: any, commandStack: any) {
  this.getGroups = function (element: any) {
    return function (groups: any[]) {
      if (is(element, 'bpmn:CallActivity')) {
        insertGroupAfter(groups, createMappingGroup(element, translate, moddle, commandStack), CALLED_ELEMENT_GROUP_ID);
      }
      return groups;
    };
  };
  propertiesPanel.registerProvider(LOW_PRIORITY, this);
}

(CallActivityDataMappingsProvider as any).$inject = ['propertiesPanel', 'translate', 'moddle', 'commandStack'];

export const callActivityDataMappingsModule = {
  __init__: ['callActivityDataMappingsProvider'],
  callActivityDataMappingsProvider: ['type', CallActivityDataMappingsProvider],
};
