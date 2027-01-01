// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

/**
 * The decision a Business Rule Task calls, and its version when it is a shared DMN.
 *
 * Spiff's own "Select Decision Table" holds the whole reference,
 * `library:<dmn>:<decision>@latest` or `...@3`. This adds a second field to the
 * same group that changes only the part after the `@`.
 */
// @ts-expect-error upstream properties panel has no type declarations
import { SelectEntry, isSelectEntryEdited } from '@bpmn-io/properties-panel';
// @ts-expect-error upstream properties panel has no type declarations
import { useService } from 'bpmn-js-properties-panel';
// @ts-expect-error missing type declarations
import { getExtensionValue, setExtensionValue } from 'bpmn-js-spiffworkflow/app/spiffworkflow/extensions/extensionHelpers';

import { LIBRARY_DMN_LATEST_REQUESTED, parseLibraryReference } from './libraryReference';

const DECISION = 'spiffworkflow:CalledDecisionId';

/** Spiff's "Select Decision Table", with a label on its empty option. */
function DecisionTableEntry({ element, label, description }: any) {
  const moddle = useService('moddle');
  const commandStack = useService('commandStack');
  const eventBus = useService('eventBus');
  const translate: any = useService('translate');
  return SelectEntry({
    id: `extension_${DECISION}`,
    element,
    label,
    description,
    getValue: () => getExtensionValue(element.businessObject, DECISION),
    getOptions: () => {
      let options: { value: string; label: string }[] = [];
      const collect = (event: any) => { options = event.options; };
      eventBus.on('spiff.dmn_files.returned', collect);
      eventBus.fire('spiff.dmn_files.requested', { eventBus });
      eventBus.off('spiff.dmn_files.returned', collect);
      return [{ value: '', label: translate('No decision selected') }, ...options];
    },
    setValue: (value: string) => setExtensionValue(element, DECISION, value, moddle, commandStack),
  });
}

function LibraryVersionEntry(props: any) {
  const { element } = props;
  const moddle = useService('moddle');
  const commandStack = useService('commandStack');
  const eventBus = useService('eventBus');
  const translate: any = useService('translate');
  const reference = parseLibraryReference(getExtensionValue(element.businessObject, DECISION));
  return SelectEntry({
    ...props,
    label: translate('Library version'),
    description: translate('Publishing the process saves a copy of this version.'),
    getValue: () => reference?.version ?? '',
    getOptions: () => {
      const latest = Number(eventBus.fire(LIBRARY_DMN_LATEST_REQUESTED, { key: reference?.key })) || 0;
      const versions = Array.from({ length: latest }, (_, index) => String(latest - index));
      // Keep showing what is saved, even while the library is loading or the DMN is gone.
      if (reference && reference.version !== 'latest' && !versions.includes(reference.version)) {
        versions.unshift(reference.version);
      }
      return [
        { value: 'latest', label: translate('Latest') },
        ...versions.map((version) => ({ value: version, label: translate('Version {version}', { version }) })),
      ];
    },
    setValue: (version: string) => {
      if (reference) setExtensionValue(element, DECISION, `${reference.decision}@${version}`, moddle, commandStack);
    },
  });
}

export function LibraryDecisionVersionProvider(this: any, propertiesPanel: any) {
  this.getGroups = (element: any) => (groups: any[]) => {
    const group = groups.find((item) => item.id === 'business_rule_properties');
    if (group) group.entries[0].component = DecisionTableEntry;
    if (group && parseLibraryReference(getExtensionValue(element.businessObject, DECISION))) {
      // After the decision, before the Launch Editor button.
      group.entries.splice(1, 0, {
        id: 'library-decision-version', element, component: LibraryVersionEntry, isEdited: isSelectEntryEdited,
      });
    }
    return groups;
  };
  // Below Spiff's 500, so its group is already there.
  propertiesPanel.registerProvider(400, this);
}
(LibraryDecisionVersionProvider as any).$inject = ['propertiesPanel'];

export const libraryDecisionVersionModule = {
  __init__: ['libraryDecisionVersionProvider'],
  libraryDecisionVersionProvider: ['type', LibraryDecisionVersionProvider],
};
