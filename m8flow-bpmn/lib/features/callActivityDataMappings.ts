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
import { useService } from 'bpmn-js-properties-panel';
import { insertGroupAfter } from './propertiesPanelGroups';
import {
  associationMappings,
  validateMappingReferences,
  writeMappings,
  type CallActivityProcessIo,
  type MappingDraft,
} from './callActivityDataMappingModel';

export { associationMappings, validateMappingReferences, writeMappings } from './callActivityDataMappingModel';
export type { CallActivityProcessIo, MappingDraft } from './callActivityDataMappingModel';

const LOW_PRIORITY = 500;
const CALLED_ELEMENT_GROUP_ID = 'called_element';
export const CALL_ACTIVITY_PROCESS_IO_REQUESTED = 'm8flow.callactivity.process_io.requested';
export const CALL_ACTIVITY_PROCESS_IO_RETURNED = 'm8flow.callactivity.process_io.returned';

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
      setProcessIo({
        inputs: (localIo?.dataInputs ?? []).filter((item: any) => item.name).map((item: any) => ({ id: item.id ?? '', name: item.name })),
        outputs: (localIo?.dataOutputs ?? []).filter((item: any) => item.name).map((item: any) => ({ id: item.id ?? '', name: item.name })),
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
  const childField = direction === 'input' ? 'target' : 'source';

  const update = (index: number, field: 'source' | 'target', value: string) => {
    const next = mappings.map((mapping, mappingIndex) =>
      mappingIndex === index ? { ...mapping, [field]: value } : mapping,
    );
    setDrafts(next);
  };

  const save = () => {
    if (mappings.some((mapping) => validateMappingReferences(mapping, direction, definitions, processIo).length > 0)) return;
    writeMappings(element, direction, mappings, moddle, commandStack);
    setDrafts(null);
  };

  const entries = mappings.map((mapping, index) => h(
    'div',
    { class: 'm8flow-call-mapping-row', key: `${direction}-${index}` },
    ...(['source', 'target'] as const).map((field) => {
      const isChildField = field === childField;
      const label = field === 'source' ? sourceLabel : targetLabel;
      if (isChildField) {
        const currentValue = mapping[field];
        const hasCurrentOption = childOptions.some((option: any) => option.name === currentValue);
        return h('label', { key: field }, label,
          h('select', {
            class: 'bio-properties-panel-input',
            value: currentValue,
            disabled: processIo === null,
            onChange: (event: any) => update(index, field, event.currentTarget.value),
            'aria-label': `${label} ${index + 1}`,
          },
          h('option', { value: '' }, processIo === null ? translate('Loading called process…') : translate('Select a declared value')),
          !hasCurrentOption && currentValue ? h('option', { value: currentValue }, `${currentValue} (${translate('not declared')})`) : null,
          childOptions.map((option: any) => h('option', { value: option.name, key: option.id || option.name }, option.name)),
          ),
        );
      }
      return h('label', { key: field }, label,
        h('input', {
          class: 'bio-properties-panel-input',
          value: mapping[field],
          onInput: (event: any) => update(index, field, event.currentTarget.value),
          'aria-label': `${label} ${index + 1}`,
        }),
      );
    }),
    h('button', {
      type: 'button',
      class: 'bio-properties-panel-button m8flow-call-mapping-remove',
      onClick: () => {
        const next = mappings.filter((_item, mappingIndex) => mappingIndex !== index);
        if (drafts === null || next.length === 0) {
          writeMappings(element, direction, [], moddle, commandStack);
        } else if (next.length && next.every((item) => item.source.trim() && item.target.trim())) {
          const referencesAreValid = next.every((item) =>
            validateMappingReferences(item, direction, definitions, processIo).length === 0,
          );
          if (referencesAreValid) {
            writeMappings(element, direction, next, moddle, commandStack);
            setDrafts(null);
          } else {
            setDrafts(next);
          }
        } else {
          setDrafts(next);
        }
      },
    }, translate('Remove')),
  ));

  const mappingErrors = mappings.flatMap((mapping) =>
    validateMappingReferences(mapping, direction, definitions, processIo),
  );
  const canSave = mappings.length > 0 && mappingErrors.length === 0;

  return h('div', { class: 'm8flow-call-mapping-list' },
    ...entries,
    ioError ? h('p', { class: 'bio-properties-panel-description', role: 'alert' }, ioError) : null,
    !processId ? h('p', { class: 'bio-properties-panel-description' }, translate('Select a called process to configure mappings.')) : null,
    processIo && childOptions.length === 0
      ? h('p', { class: 'bio-properties-panel-description' }, translate('The called process has no declared values for this mapping direction.'))
      : null,
    h('div', { class: 'm8flow-call-mapping-actions' },
      h('button', {
        type: 'button',
        class: 'bio-properties-panel-button',
        disabled: !processId || processIo === null || childOptions.length === 0,
        onClick: () => setDrafts([...mappings, { source: '', target: '' }]),
      }, translate('Add mapping')),
      drafts !== null && canSave
        ? h('button', {
          type: 'button',
          class: 'bio-properties-panel-button',
          onClick: save,
        }, translate('Save mappings'))
        : null,
    ),
    mappings.length > 0 && mappingErrors.length > 0
      ? h('p', { class: 'bio-properties-panel-description', role: 'alert' }, mappingErrors.join(' '))
      : null,
  );
}

function createMappingGroup(element: any, direction: 'input' | 'output', translate: any, moddle: any, commandStack: any) {
  return {
    id: direction === 'input' ? 'call_activity_input_mappings' : 'call_activity_output_mappings',
    label: translate(direction === 'input' ? 'Input mappings' : 'Output mappings'),
    entries: [{
      id: `${direction}_mapping_list`,
      element,
      direction,
      moddle,
      commandStack,
      translate,
      component: MappingList,
    }],
  };
}

export function CallActivityDataMappingsProvider(this: any, propertiesPanel: any, translate: any, moddle: any, commandStack: any) {
  this.getGroups = function (element: any) {
    return function (groups: any[]) {
      if (is(element, 'bpmn:CallActivity')) {
        insertGroupAfter(groups, createMappingGroup(element, 'input', translate, moddle, commandStack), CALLED_ELEMENT_GROUP_ID);
        const inputIndex = groups.findIndex((group) => group.id === 'call_activity_input_mappings');
        groups.splice(inputIndex + 1, 0, createMappingGroup(element, 'output', translate, moddle, commandStack));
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

