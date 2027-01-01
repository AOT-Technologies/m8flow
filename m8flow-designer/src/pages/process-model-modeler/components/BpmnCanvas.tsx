// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Thin React host shell around `m8flow-bpmn/lib/Modeler` (camunda-bpmn-js
 * shaped). Engine modules, palette, zoom chrome, panel wiring, and CSS live
 * in the package. This file owns containers, Spiff→dialog/routing/HTTP
 * binding, panel toggle, and dirty/save UI.
 */
import { forwardRef, lazy, Suspense, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { PanelRightClose, PanelRightOpen, Redo2, Undo2 } from 'lucide-react';
import type { ParseKeys } from 'i18next';
import { useTranslation } from 'react-i18next';
import Modeler from 'm8flow-bpmn/lib/Modeler';
import {
  CONNECTOR_PROFILES_REQUESTED,
  CONNECTOR_PROFILES_RETURNED,
} from 'm8flow-bpmn/lib/features/connectorProfileCatalog';
import {
  CALL_ACTIVITY_PROCESS_IO_REQUESTED,
  CALL_ACTIVITY_PROCESS_IO_RETURNED,
} from 'm8flow-bpmn/lib/features/callActivityDataMappingEvents';
import { LIBRARY_DMN_LATEST_REQUESTED, parseLibraryReference } from 'm8flow-bpmn/lib/features/libraryReference';
import type { CallActivityProcessIo } from 'm8flow-bpmn/lib/features/callActivityDataMappingModel';

import {
  CallActivitySearchDialog,
  callActivitySearchInitialQuery,
  includeCurrentModelProcesses,
} from './CallActivitySearchDialog';
import type { CallActivitySearchProcessModel, CallActivitySearchSession } from './CallActivitySearchDialog';
import type { EditorDialogSession } from './EditorDialog';
import type { FormSchemaEditorSession } from './FormSchemaEditor';
import type { DiagramCanvasHandle } from './DiagramCanvasHandle';
import { formSchemaBaseFromLabel, SCHEMA_SUFFIX } from './formSchemaFiles';
import {
  applyScriptUnitTestsToElement,
  readScriptUnitTests,
  type ScriptUnitTestCase,
} from '../scriptUnitTests';
import i18n from '@/i18n';
import type { ScriptUnitTestRunResult } from '@/lib/api';
import type { DmnLibraryItem } from '@/lib/dmnLibraryApi';
import { diagramTranslateModule, followDiagramLanguage } from '@/lib/diagramI18n';

// Lazy — the "Launch Editor" popup pulls in Monaco (a large, independent
// library tree). Loading it only when a task's script/instructions editor is
// actually opened keeps it out of the initial BpmnCanvas chunk.
const EditorDialog = lazy(() =>
  import('./EditorDialog').then((module) => ({ default: module.EditorDialog })),
);
const FormSchemaEditor = lazy(() =>
  import('./FormSchemaEditor').then((module) => ({ default: module.FormSchemaEditor })),
);

// Human-readable headings for the script editors bpmn-js-spiffworkflow can
// launch (keyed by the `scriptType` it puts on the `spiff.script.edit` event).
const SCRIPT_EDITOR_TITLE_KEYS: Record<string, ParseKeys> = {
  'bpmn:script': 'modeler.canvas.editScript',
  'spiffworkflow:PreScript': 'modeler.canvas.editPreScript',
  'spiffworkflow:PostScript': 'modeler.canvas.editPostScript',
};

// Call Activity search uses the definitions to find processes in the open file.
function findDefinitionsRoot(businessObject: any): any {
  if (businessObject.$type === 'bpmn:Definitions') return businessObject;
  if (businessObject.$parent) return findDefinitionsRoot(businessObject.$parent);
  return null;
}

/** Minimal shape BpmnCanvas needs from a process model's file list — kept
 * this narrow (not api.ts's ProcessModelDetailFile) so this file stays
 * decoupled from the host page's API types. */
export type BpmnCanvasFile = {
  name: string;
  decision_id?: string | null;
  /** .dmn only: every decision in the file; `decision_id` is the first. */
  decisions?: { id: string; name: string }[] | null;
};

/** Select Decision Table options. Without `listAllDecisions` (the backend's
 * m8flow-core has no decision sources) this is exactly the old list: one option
 * per .dmn file, valued with its first decision. With it, every decision of
 * every .dmn file is offered, labelled `file.dmn · decision name`. */
export function decisionTableOptions(
  files: BpmnCanvasFile[],
  listAllDecisions = false,
): { label: string; value: string }[] {
  const dmnFiles = files.filter((f) => /\.dmn$/i.test(f.name));
  if (!listAllDecisions) {
    return dmnFiles
      .filter((f) => f.decision_id)
      .map((f) => ({ label: f.name, value: f.decision_id as string }));
  }
  return dmnFiles.flatMap((f) => {
    const decisions = f.decisions?.length
      ? f.decisions
      : f.decision_id
        ? [{ id: f.decision_id, name: '' }]
        : [];
    return decisions.map((d) => ({
      label: `${f.name} · ${d.name || d.id}`,
      value: d.id,
    }));
  });
}

/** `Library: DMN · decision`, or only the DMN when both have the same name. */
const libraryDecisionLabel = (dmn: string, decision: string) => (
  dmn.trim().toLowerCase() === decision.trim().toLowerCase()
    ? i18n.t('dmnLibrary.optionSameName', { dmn })
    : i18n.t('dmnLibrary.option', { dmn, decision })
);

/** Options for the tenant's shared DMN files, set to the latest version. The
 * selected task's own reference keeps its version, and is listed even when the
 * library no longer has it, so the field never looks empty. */
export function libraryDecisionOptions(
  library: DmnLibraryItem[],
  current?: string,
): { label: string; value: string }[] {
  const selected = parseLibraryReference(current);
  const options = library.flatMap((dmn) => dmn.published_decisions.map((decision) => {
    const reference = `library:${dmn.key}:${decision.id}`;
    return {
      label: libraryDecisionLabel(dmn.display_name, decision.name || decision.id),
      value: selected?.decision === reference ? (current as string) : `${reference}@latest`,
    };
  }));
  if (selected && !options.some((option) => option.value === current)) {
    options.push({
      label: libraryDecisionLabel(selected.key, selected.decisionId),
      value: current as string,
    });
  }
  return options;
}

function calledDecision(element: any): string | undefined {
  return element?.businessObject?.extensionElements?.get('values')
    .find((item: any) => item.$type?.toLowerCase() === 'spiffworkflow:calleddecisionid')?.value;
}

/** The .dmn file holding `decisionId`: its first decision, or any decision it
 * lists. A file name saved by older designers is returned as is. */
export function dmnFileForDecision(files: BpmnCanvasFile[], decisionId: string): string {
  const file =
    files.find((f) => f.decision_id === decisionId) ??
    files.find((f) => f.decisions?.some((d) => d.id === decisionId));
  return file?.name ?? decisionId;
}

export type BpmnCanvasProps = {
  xml: string;
  /** Keep the full BPMN properties panel available while preventing model
   * edits for users who only have read permission. */
  readOnly?: boolean;
  /** Fires whenever the diagram's dirty state changes (an edit after the
   * last load/save, or a return to the last-saved command-stack position
   * via undo). */
  onDirtyChange?: (dirty: boolean) => void;
  /** This diagram's own process model's files — answers the User Task
   * properties panel's JSON Schema Filename dropdown
   * (`spiff.json_schema_files.requested`), filtered to `*-schema.json` the
   * same way m8flow-frontend's TemplateFileDiagramPage does. */
  files?: BpmnCanvasFile[];
  /** List every decision of every .dmn file in Select Decision Table, not
   * just each file's first one. From the `decision_registry_enabled`
   * capability, true when the backend's m8flow-core supports it; false keeps
   * today's list. */
  listAllDecisions?: boolean;
  /** The tenant's shared DMN files, offered in Select Decision Table. */
  dmnLibrary?: DmnLibraryItem[];
  /** Launch Editor for a shared DMN. Omit without permission to view it. */
  onLaunchLibraryDmn?: (key: string) => void;
  /** Reads/writes a file by name in this same process model, for the JSON
   * Schema field's "Launch Editor" round trip (`spiff.file.edit`). Launch
   * Editor no-ops without read+write+create (no model context to persist
   * against). Empty filename is valid — it opens the create-files flow. */
  onReadFile?: (fileName: string) => Promise<string>;
  onWriteFile?: (fileName: string, content: string) => Promise<void>;
  onCreateFile?: (fileName: string, content: string) => Promise<void>;
  /** After Create Files, refresh this model's file list so the JSON Schema
   * Filename dropdown includes the new `*-schema.json`. */
  onFilesChanged?: () => void;
  /** Business Rule Task's "Launch Editor" (`spiff.dmn.edit`) — navigates to
   * the selected .dmn file's own modeler page. Fire-and-forget (the button
   * doesn't wait on a response event, per bpmn-js-spiffworkflow's own
   * SpiffExtensionLaunchButton: no `listenEvent` is configured for this one,
   * unlike the JSON Schema field's Launch Editor). No-ops if omitted. */
  onLaunchDmnEditor?: (fileName: string) => void;
  /** Every process model in this tenant — feeds Call Activity's "Search"
   * button (`spiff.callactivity.search`), which searches across models
   * (unlike JSON Schema/DMN, which only search *this* model's own files). */
  processModels?: CallActivitySearchProcessModel[];
  /** This model/file's identity lets the picker include its own BPMN processes
   * while the model is still a draft. */
  currentProcessModel?: Omit<CallActivitySearchProcessModel, 'processes'> & { fileName: string };
  /** Call Activity's "Launch Editor" (`spiff.callactivity.edit`) — navigates
   * to the called process's BPMN modeler page/diagram. Also fire-and-forget,
   * same as onLaunchDmnEditor. */
  onLaunchCallActivityEditor?: (processId: string, currentFileName?: string) => void;
  /** Fetches declared inputs/outputs for a called process in this tenant. */
  onFetchCallActivityProcessIo?: (processId: string) => Promise<CallActivityProcessIo>;
  /** Selects the BPMN diagram whose plane references this process ID. */
  initialProcessId?: string | null;
  /** Service Task's connector operator dropdown (`spiff.service_tasks.requested`).
   * Unlike Phases 1-3's props (already-loaded data or a per-tenant list
   * fetched once up front), this is a genuine on-demand async fetch — the
   * connector catalog is only needed the first time a Service Task's group
   * is opened. */
  onFetchServiceTaskOperators?: () => Promise<BpmnCanvasServiceTaskOperator[]>;
  /** Service Task Config tab profile picker (`m8flow.connector_profiles.requested`).
   * Active profiles only (`include_inactive=false`). Viewer/reviewer can read. */
  onFetchConnectorProfiles?: (connectorType: string) => Promise<BpmnCanvasConnectorProfilePicker>;
  /**
   * Script-task Launch Editor unit-test Run. Ad-hoc body (current editor
   * script + JSON cases), not a stored `unit_test_id` — the diagram may be
   * unsaved. Omit on templates; pre/post editors never call this.
   */
  onRunScriptUnitTest?: (input: {
    python_script: string;
    input_json: Record<string, unknown>;
    expected_output_json: Record<string, unknown>;
  }) => Promise<ScriptUnitTestRunResult>;
};

export type BpmnCanvasServiceTaskOperator = {
  id: string;
  parameters: { id: string; type: string }[];
  connectorId?: string;
  connectorName?: string;
  name?: string;
};

export type BpmnCanvasConnectorProfilePicker = {
  profiles: { profile_name: string; display_name: string }[];
  hiddenFieldIds: string[];
  supportsProfiles: boolean;
};

export const BpmnCanvas = forwardRef<DiagramCanvasHandle, BpmnCanvasProps>(function BpmnCanvas(
  {
    xml,
    readOnly = false,
    onDirtyChange,
    files,
    listAllDecisions,
    dmnLibrary,
    onLaunchLibraryDmn,
    onReadFile,
    onWriteFile,
    onCreateFile,
    onFilesChanged,
    onLaunchDmnEditor,
    processModels,
    currentProcessModel,
    onLaunchCallActivityEditor,
    onFetchCallActivityProcessIo,
    initialProcessId,
    onFetchServiceTaskOperators,
    onFetchConnectorProfiles,
    onRunScriptUnitTest,
  },
  ref,
) {
  const { t } = useTranslation();
  const canvasRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const zoomSlotRef = useRef<HTMLDivElement>(null);
  const readOnlyRef = useRef(readOnly);
  const commandStackOriginalsRef = useRef<{
    execute: (...args: any[]) => unknown;
    undo: (...args: any[]) => unknown;
    redo: (...args: any[]) => unknown;
  } | null>(null);
  // No type declarations ship for BpmnModeler + these constructor options
  // together (additionalModules/moddleExtensions are typed `any` upstream);
  // `any` here is the honest type, not a shortcut.
  const [modeler, setModeler] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  // Expanded view (zoom pill) hides the panel until the user opens it with
  // the panel toggle; leaving expanded view restores what they had.
  const expandedRef = useRef(false);
  const panelBeforeExpandRef = useRef(true);
  useEffect(() => {
    if (!expandedRef.current) panelBeforeExpandRef.current = panelOpen;
  }, [panelOpen]);
  // Mirrors the command stack's own canUndo/canRedo so the buttons below can
  // disable themselves; refreshed from the same commandStack.changed
  // subscription that drives dirty-tracking.
  const [history, setHistory] = useState({ canUndo: false, canRedo: false });
  // Active "Launch Editor" popup session (script / instructions), or null when
  // no editor is open. Answers bpmn-js-spiffworkflow's `spiff.*.edit` events
  // with a Monaco modal (EditorDialog), mirroring spiffworkflow-frontend.
  const [editorSession, setEditorSession] = useState<EditorDialogSession | null>(null);
  // Active Call Activity "Search" popup, or null when closed — same pattern
  // as editorSession, answering spiff.callactivity.search.
  const [callActivitySearchSession, setCallActivitySearchSession] =
    useState<CallActivitySearchSession | null>(null);
  const [formEditorSession, setFormEditorSession] = useState<FormSchemaEditorSession | null>(null);
  // Dirty-tracking follows the standard diagram-js pattern: record the
  // command-stack index at the last load/save, and compare against the
  // current index (not just "has anything changed", so undo-back-to-saved
  // correctly reports clean again). A ref, not state — it's read inside an
  // event handler, not rendered.
  const savedStackIndexRef = useRef(-1);

  // The construction effect below has an empty dep array (see its own
  // comment for why), so it can't close over `files`/`onReadFile`/
  // `onWriteFile` directly — they'd be frozen at their first-render values.
  // A ref updated every render (same pattern as m8flow-frontend's
  // useDiagramModeler.ts callbacksRef) keeps the event listeners reading
  // live values without re-mounting the whole modeler on every prop change.
  const propsRef = useRef({
    files,
    listAllDecisions,
    dmnLibrary,
    onLaunchLibraryDmn,
    onReadFile,
    onWriteFile,
    onCreateFile,
    onFilesChanged,
    onLaunchDmnEditor,
    processModels,
    currentProcessModel,
    onLaunchCallActivityEditor,
    onFetchCallActivityProcessIo,
    initialProcessId,
    onFetchServiceTaskOperators,
    onFetchConnectorProfiles,
    onRunScriptUnitTest,
  });
  useEffect(() => {
    propsRef.current = {
      files,
      listAllDecisions,
      dmnLibrary,
      onLaunchLibraryDmn,
      onReadFile,
      onWriteFile,
      onCreateFile,
      onFilesChanged,
      onLaunchDmnEditor,
      processModels,
      currentProcessModel,
      onLaunchCallActivityEditor,
      onFetchCallActivityProcessIo,
      initialProcessId,
      onFetchServiceTaskOperators,
      onFetchConnectorProfiles,
      onRunScriptUnitTest,
    };
  });

  // The library arrives after the diagram: redraw an open panel so its options show.
  useEffect(() => {
    if (modeler && dmnLibrary?.length) modeler.get('eventBus').fire('propertiesPanel.providersChanged');
  }, [modeler, dmnLibrary]);

  useImperativeHandle(ref, () => ({
    saveXML: async () => {
      if (!modeler) throw new Error(i18n.t('modeler.canvas.modelerNotReady'));
      const baseline = modeler.get('commandStack')._stackIdx as number;
      const { xml: savedXml } = await modeler.saveXML({ format: true });
      return { xml: savedXml as string, baseline };
    },
    markSaved: (baseline) => {
      if (!modeler) return false;
      const savedIdx = typeof baseline === 'number' ? baseline : modeler.get('commandStack')._stackIdx;
      savedStackIndexRef.current = savedIdx;
      const stillDirty = modeler.get('commandStack')._stackIdx !== savedIdx;
      onDirtyChange?.(stillDirty);
      return stillDirty;
    },
  }), [modeler, onDirtyChange]);

  // Construction and import are deliberately two effects, not one: React 18
  // StrictMode's dev-mode double-invoke otherwise races an in-flight
  // importXML() against destroy(), crashing bpmn-js's own import pipeline.
  // See the recipe doc above for the full explanation.
  useEffect(() => {
    if (!canvasRef.current || !panelRef.current || !zoomSlotRef.current) return undefined;

    const instance = new (Modeler as any)({
      container: canvasRef.current,
      keyboard: { bindTo: document },
      propertiesPanel: { parent: panelRef.current },
      // Top-right toolbar, not the package's bottom-left default, where the
      // zoom / expand controls went unnoticed.
      zoomControls: { parent: zoomSlotRef.current },
      additionalModules: [diagramTranslateModule],
    });
    const stopFollowingLanguage = followDiagramLanguage(() => instance.get('eventBus').fire('i18n.changed'));

    // Keep these handlers installed for the lifetime of the modeler. The
    // capability request can finish after this component mounts, so the
    // permission state must be read from a ref rather than captured here.
    const hideEditingChrome = (element?: HTMLElement) => {
      if (!readOnlyRef.current || !element) return;
      // m8flow-bpmn's `.djs-context-pad.open` rule uses `display: grid !important`.
      // A normal inline declaration loses to that stylesheet declaration.
      element.style.setProperty('display', 'none', 'important');
      element.style.pointerEvents = 'none';
    };
    instance.on('contextPad.create', ({ pad }: { pad: HTMLElement }) => hideEditingChrome(pad));
    instance.on('contextPad.open', ({ current }: { current?: { html?: HTMLElement } }) => {
      hideEditingChrome(current?.html);
    });
    instance.on('contextPad.show', ({ current }: { current?: { html?: HTMLElement } }) => {
      hideEditingChrome(current?.html);
    });

    let readOnlyObserver: MutationObserver | undefined;
    if (readOnly && panelRef.current) {
      const makePanelReadOnly = () => {
        panelRef.current?.querySelectorAll('input, textarea, select').forEach((control) => {
          if (
            control instanceof HTMLInputElement &&
            (control.type === 'checkbox' || control.type === 'radio')
          ) {
            control.disabled = true;
          } else if ('readOnly' in control) {
            (control as HTMLInputElement | HTMLTextAreaElement).readOnly = true;
          }
          control.setAttribute('aria-readonly', 'true');
        });
        panelRef.current?.querySelectorAll('button').forEach((button) => {
          if (
            button.closest('.bio-properties-panel-group-header, .bio-properties-panel-collapsible-entry-header')
          ) {
            return;
          }
          button.disabled = true;
        });
      };

      readOnlyObserver = new MutationObserver(makePanelReadOnly);
      readOnlyObserver.observe(panelRef.current, { childList: true, subtree: true });
      makePanelReadOnly();
    }

    // Context pad Pre/Post-script entries (m8flow-bpmn scriptContextPad)
    // jump to their panel textarea via propertiesPanel.showEntry — make sure
    // a panel the user hid is visible to receive it.
    instance.on('propertiesPanel.showEntry', () => setPanelOpen(true));

    instance.on('m8flow.expand.changed', ({ expanded }: { expanded: boolean }) => {
      expandedRef.current = expanded;
      setPanelOpen(expanded ? false : panelBeforeExpandRef.current);
      // The package zoomed before the panel changed width; refit for the
      // mode (fill in expanded view, fit otherwise) once React has hidden /
      // restored it.
      // Guarded: a Modeler built without the zoom controls has no refit.
      requestAnimationFrame(() => instance.get('m8flowZoomControls', false)?.refit?.());
    });

    // Answer the properties panel's "Launch Editor" buttons inline (docked
    // panel below the canvas) rather than as a popup. The buttons only
    // `eventBus.fire('spiff.script.edit' | 'spiff.markdown.edit')` and then
    // `eventBus.once()` on the matching `*.update`, so committing an edit is
    // just firing that update back on the event bus the button handed us.
    instance.on('spiff.script.edit', (event: any) => {
      const base = i18n.t(SCRIPT_EDITOR_TITLE_KEYS[event.scriptType] ?? 'modeler.canvas.editScript');
      const name = event.element?.businessObject?.name;
      const run = propsRef.current.onRunScriptUnitTest;
      const isBpmnScript = event.scriptType === 'bpmn:script';
      const unitTests =
        isBpmnScript && run && event.element
          ? {
              cases: readScriptUnitTests(event.element),
              onCommit: (cases: ScriptUnitTestCase[]) => {
                applyScriptUnitTestsToElement({
                  element: event.element,
                  cases,
                  moddle: instance.get('moddle'),
                  modeling: instance.get('modeling'),
                });
              },
              onRun: run,
            }
          : undefined;
      setEditorSession({
        title: name ? i18n.t('modeler.canvas.editorTitleWithName', { title: base, name }) : base,
        value: event.script ?? '',
        language: 'python',
        onSave: (value) =>
          event.eventBus.fire('spiff.script.update', { scriptType: event.scriptType, script: value }),
        unitTests,
      });
    });
    instance.on('spiff.markdown.edit', (event: any) => {
      setEditorSession({
        title: i18n.t('modeler.canvas.editInstructions'),
        value: event.value ?? '',
        language: 'markdown',
        // bpmn-js-spiffworkflow's Launch button already `once`s
        // `spiff.markdown.update` and writes `spiffworkflow:InstructionsForEndUser`
        // (or GuestConfirmation) via setExtensionValue — the engine reads that
        // extension body. Fall back to the same event name the old canvas
        // hardcoded if listenEvent is missing.
        onSave: (value) =>
          event.eventBus.fire(event.listenEvent || 'spiff.markdown.update', { value }),
      });
    });

    // JSON Schema Filename dropdown (User Task "Web Form" group) — answered
    // from this diagram's own process model file list, filtered the same
    // way m8flow-frontend's TemplateFileDiagramPage.onJsonSchemaFilesRequested
    // does. No backend route needed: ProcessModelModelerPage already fetches
    // the model's file list for the breadcrumb and passes it straight through.
    instance.on('spiff.json_schema_files.requested', (event: any) => {
      const modelFiles = propsRef.current.files ?? [];
      const options = modelFiles
        .filter((f) => /[-.]schema\.json$/i.test(f.name))
        .map((f) => ({ label: f.name, value: f.name }));
      event.eventBus.fire('spiff.json_schema_files.returned', { options });
    });

    // Task Metadata Keys autocomplete — m8flow-frontend's own useDiagramModeler.ts
    // answers this from a TASK_METADATA app-config value that's unset in every
    // env/compose file in this repo, so in practice it always answers `null`
    // today. Mirroring that (not inventing a key list) lets
    // SpiffExtensionTaskMetadata.jsx fall back to whatever metadata keys
    // already exist in the diagram's own XML, same as production.
    instance.on('spiff.task_metadata_keys.requested', (event: any) => {
      event.eventBus.fire('spiff.task_metadata_keys.returned', { keys: null });
    });

    // "Launch Editor" next to the JSON Schema Filename field. Empty
    // filename is not a dead click: name the form from the selected user
    // task and create the companion files if they are missing, then open
    // the editor. A selected filename opens those companions.
    instance.on('spiff.file.edit', (event: any) => {
      const selectedFileName: string | undefined = event.value || undefined;
      const {
        onReadFile: read,
        onWriteFile: write,
        onCreateFile: create,
        onFilesChanged: filesChanged,
      } = propsRef.current;
      if (!read || !write || !create) return;

      const selected = instance.get('selection')?.get?.()?.[0];
      const label = selected?.businessObject?.name || selected?.id || 'form';
      const fileName = selectedFileName ?? `${formSchemaBaseFromLabel(label)}${SCHEMA_SUFFIX}`;

      setFormEditorSession({
        fileName,
        createIfMissing: !selectedFileName,
        onReadFile: read,
        onWriteFile: write,
        onCreateFile: create,
        onCommitted: (schemaFileName) => {
          if (event.listenEvent) {
            event.eventBus.fire(event.listenEvent, { value: schemaFileName });
          }
          filesChanged?.();
        },
      });
    });

    // Select Decision Table dropdown (Business Rule Task group) — same
    // file-list-filtering pattern as JSON Schema Filename above, filtered to
    // .dmn instead. The option value becomes calledDecisionId, which the
    // engine resolves as a decision id, so it is the file's `decision_id`
    // from the model's file list — a file name there fails Start with
    // "No DMN Diagram available".
    instance.on('spiff.dmn_files.requested', (event: any) => {
      const selected = calledDecision(instance.get('selection').get()[0]);
      const options = [
        ...decisionTableOptions(propsRef.current.files ?? [], propsRef.current.listAllDecisions),
        ...libraryDecisionOptions(propsRef.current.dmnLibrary ?? [], selected),
      ];
      event.eventBus.fire('spiff.dmn_files.returned', { options });
    });

    instance.on(LIBRARY_DMN_LATEST_REQUESTED, (event: any) =>
      propsRef.current.dmnLibrary?.find((dmn) => dmn.key === event.key)?.latest_version);

    // "Launch Editor" next to Select Decision Table — navigates to the
    // chosen .dmn file's own modeler page (DmnCanvas), reusing
    // ProcessModelModelerPage's existing file-extension routing rather than
    // an inline editor. Unlike spiff.file.edit above, this event carries no
    // listenEvent to fire back (confirmed in bpmn-js-spiffworkflow's own
    // SpiffExtensionLaunchButton source) — it's fire-and-forget by design.
    // The value is the calledDecisionId; open the file holding that decision.
    // A file name saved by older designers still opens that file.
    instance.on('spiff.dmn.edit', (event: any) => {
      const value: string | undefined = event.value || undefined;
      if (!value) return;
      const shared = parseLibraryReference(value);
      if (shared) {
        propsRef.current.onLaunchLibraryDmn?.(shared.key);
        return;
      }
      const fileName = dmnFileForDecision(propsRef.current.files ?? [], value);
      propsRef.current.onLaunchDmnEditor?.(fileName);
    });

    // Call Activity's "Search" button — opens a picker over every process
    // model in this tenant (cross-model, unlike JSON Schema/DMN's per-model
    // file lists) and, on selection, fires the exact
    // `spiff.callactivity.update` round trip CallActivityPropertiesProvider's
    // own FindProcessButton already listens for. No reference implementation
    // to port here (m8flow-frontend's onSearchProcessModels is a no-op in
    // its one real consumer) — CallActivitySearchDialog is new.
    instance.on('spiff.callactivity.search', (event: any) => {
      const current = propsRef.current.currentProcessModel;
      const rootElement = instance.get('canvas')?.getRootElement?.();
      const definitions = rootElement?.businessObject
        ? findDefinitionsRoot(rootElement.businessObject)
        : null;
      const currentProcesses = (definitions?.rootElements ?? [])
        .filter((element: any) => element.$type === 'bpmn:Process' && typeof element.id === 'string')
        .map((process: any) => ({ id: process.id as string, fileName: current?.fileName ?? '' }));
      const models = includeCurrentModelProcesses(
        propsRef.current.processModels ?? [],
        current,
        currentProcesses,
      );
      setCallActivitySearchSession({
        processModels: models,
        initialQuery: callActivitySearchInitialQuery(event.processId, models),
        onSelect: (processId) => {
          event.eventBus.fire('spiff.callactivity.update', { element: event.element, value: processId });
        },
      });
    });

    // Call Activity's "Launch Editor" — navigates to the called process
    // model's own modeler page. Fire-and-forget, same as spiff.dmn.edit
    // (confirmed in CallActivityPropertiesProvider.js's own LaunchEditorButton:
    // no listenEvent is registered).
    instance.on('spiff.callactivity.edit', (event: any) => {
      const processModelId: string | undefined = event.processId || undefined;
      if (!processModelId) return;
      const current = propsRef.current.currentProcessModel;
      const definitions = instance.getDefinitions?.();
      const isInCurrentFile = (definitions?.rootElements ?? []).some(
        (element: any) => element.$type === 'bpmn:Process' && element.id === processModelId,
      );
      propsRef.current.onLaunchCallActivityEditor?.(
        processModelId,
        isInCurrentFile ? current?.fileName : undefined,
      );
    });

    // Call Activity mapping groups request the declared I/O of a target that
    // is outside the BPMN file currently loaded. Same-file targets are read
    // directly from the current moddle definitions inside the panel. The host
    // resolves external targets through the tenant-scoped process-model file
    // API and returns only the process declarations requested.
    instance.on(CALL_ACTIVITY_PROCESS_IO_REQUESTED, async (event: any) => {
      const fetchProcessIo = propsRef.current.onFetchCallActivityProcessIo;
      const eventBus = instance.get('eventBus');
      if (!fetchProcessIo) {
        eventBus.fire(CALL_ACTIVITY_PROCESS_IO_RETURNED, {
          requestId: event.requestId,
          error: 'Could not load the called process declarations.',
        });
        return;
      }
      try {
        const processIo = await fetchProcessIo(event.processId);
        eventBus.fire(CALL_ACTIVITY_PROCESS_IO_RETURNED, {
          requestId: event.requestId,
          processIo,
        });
      } catch (error) {
        eventBus.fire(CALL_ACTIVITY_PROCESS_IO_RETURNED, {
          requestId: event.requestId,
          error: error instanceof Error ? error.message : 'Could not load the called process declarations.',
        });
      }
    });

    // Service Task's connector operator dropdown. The Action tab (and, once
    // the catalog is known-non-empty, ServiceTaskOperatorSelect) fires
    // `spiff.service_tasks.requested`. Empty catalogs are cached by
    // `serviceTaskOperatorCatalog` so the vendor select is never mounted
    // against `[]` (it would ignore empty and re-request every render).
    // Source is `GET /connectors-grouped`, reshaped client-side into the
    // flat `{id, parameters}[]` shape the select expects.
    instance.on('spiff.service_tasks.requested', (event: any) => {
      const fetchOperators = propsRef.current.onFetchServiceTaskOperators;
      if (!fetchOperators) {
        event.eventBus.fire('spiff.service_tasks.returned', { serviceTaskOperators: [] });
        return;
      }
      fetchOperators()
        .then((serviceTaskOperators) => {
          event.eventBus.fire('spiff.service_tasks.returned', { serviceTaskOperators });
        })
        .catch((err: unknown) => {
          console.error('Failed to load service task operators:', err);
          event.eventBus.fire('spiff.service_tasks.returned', { serviceTaskOperators: [] });
        });
    });

    instance.on(
      CONNECTOR_PROFILES_REQUESTED,
      (event: { eventBus: { fire: (type: string, payload: unknown) => void }; connectorType?: string }) => {
        const connectorType = event.connectorType || '';
        const fetchProfiles = propsRef.current.onFetchConnectorProfiles;
        const empty = {
          connectorType,
          profiles: [],
          hiddenFieldIds: [],
          supportsProfiles: false,
        };
        if (!fetchProfiles || !connectorType) {
          event.eventBus.fire(CONNECTOR_PROFILES_RETURNED, empty);
          return;
        }
        fetchProfiles(connectorType)
          .then((payload) => {
            event.eventBus.fire(CONNECTOR_PROFILES_RETURNED, {
              connectorType,
              profiles: payload.profiles,
              hiddenFieldIds: payload.hiddenFieldIds,
              supportsProfiles: payload.supportsProfiles,
            });
          })
          .catch((err: unknown) => {
            console.error('Failed to load connector profiles:', err);
            event.eventBus.fire(CONNECTOR_PROFILES_RETURNED, empty);
          });
      },
    );

    setModeler(instance);

    return () => {
      stopFollowingLanguage();
      readOnlyObserver?.disconnect();
      instance.destroy();
    };
  }, []);

  // Apply permission changes to an already-created modeler as well. This is
  // intentionally separate from construction: SessionProvider starts with a
  // fail-closed value and resolves the backend capability asynchronously.
  useEffect(() => {
    readOnlyRef.current = readOnly;
    if (!modeler) return undefined;

    const commandStack = modeler.get('commandStack');
    if (!commandStackOriginalsRef.current) {
      commandStackOriginalsRef.current = {
        execute: commandStack.execute,
        undo: commandStack.undo,
        redo: commandStack.redo,
      };
    }
    const originals = commandStackOriginalsRef.current;
    const noOp = () => undefined;
    commandStack.execute = readOnly ? noOp : originals.execute;
    commandStack.undo = readOnly ? noOp : originals.undo;
    commandStack.redo = readOnly ? noOp : originals.redo;

    const applyChromeVisibility = () => {
      // diagram-js versions can attach the context pad outside the configured
      // canvas container, so scope-by-host misses the actual toolbar. This
      // page mounts one BPMN modeler at a time; while it is read-only, hide
      // diagram-js editing chrome wherever it is attached in the document.
      document.querySelectorAll<HTMLElement>('.djs-palette, .djs-context-pad').forEach((element) => {
        if (readOnly) {
          element.style.setProperty('display', 'none', 'important');
          element.style.pointerEvents = 'none';
        } else {
          element.style.removeProperty('display');
          element.style.removeProperty('pointer-events');
        }
      });
    };
    applyChromeVisibility();
    const observer = new MutationObserver(applyChromeVisibility);
    observer.observe(document.body, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [modeler, readOnly]);

  useEffect(() => {
    if (!modeler) return undefined;

    // Only start dirty-tracking once import settles — attaching before
    // would risk import's own internal command-stack activity (there isn't
    // any for a plain importXML, but this ordering is the safe default)
    // being misread as a user edit.
    const checkDirty = () => {
      const stack = modeler.get('commandStack');
      onDirtyChange?.(stack._stackIdx !== savedStackIndexRef.current);
      setHistory({ canUndo: stack.canUndo(), canRedo: stack.canRedo() });
    };

    modeler
      .importXML(xml)
      .then(() => {
        setError(null);
        savedStackIndexRef.current = modeler.get('commandStack')._stackIdx;
        onDirtyChange?.(false);
        setHistory({ canUndo: false, canRedo: false });
        modeler.on('commandStack.changed', checkDirty);
        if (initialProcessId) {
          const definitions = modeler.getDefinitions?.();
          const diagram = (definitions?.diagrams ?? []).find(
            (candidate: any) => candidate.plane?.bpmnElement?.id === initialProcessId,
          );
          if (diagram) {
            void modeler.open(diagram.id).catch((err: unknown) => {
              console.warn('Could not open called process diagram:', err);
            });
          }
        }
        // Best-effort cosmetic fit — needs both arguments, per the recipe;
        // omitting 'auto' throws a non-finite-scale error.
        try {
          modeler.get('canvas').zoom('fit-viewport', 'auto');
        } catch (zoomErr) {
          console.warn('zoom-to-fit failed (cosmetic only):', zoomErr);
        }
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : i18n.t('modeler.canvas.renderFailed'));
      });

    return () => modeler.off('commandStack.changed', checkDirty);
  }, [modeler, xml, onDirtyChange, initialProcessId]);

  return (
    // data-m8flow-expand-root: the zoom pill's expand button takes the
    // properties panel and undo/redo along with the canvas.
    <div data-m8flow-expand-root className={`relative flex size-full${readOnly ? ' m8flow-bpmn--read-only' : ''}`}>
      {error ? (
        <p className="absolute inset-x-0 top-0 z-10 p-4 text-sm text-destructive" role="alert">
          {error}
        </p>
      ) : null}
      <div className="m8flow-bpmn relative min-w-0 flex-1">
        <div ref={canvasRef} className="size-full" />
        {/* Top-right toolbar: zoom / expand pill (mounted by m8flow-bpmn into
            zoomSlotRef), undo / redo, properties-panel toggle. React renders
            no children into the slot, so it leaves the pill alone. */}
        <div className="absolute top-5 right-5 z-10 flex items-center gap-2">
          <div ref={zoomSlotRef} />
          {!readOnly ? (
            <div className="flex items-center gap-0.5 rounded-full border border-border bg-card p-1 shadow-sm">
              <button
                type="button"
                title={t('modeler.canvas.undo')}
                aria-label={t('modeler.canvas.undo')}
                disabled={!history.canUndo}
                onClick={() => modeler?.get('commandStack').undo()}
                className="flex size-[30px] items-center justify-center rounded-full text-muted-foreground hover:bg-border disabled:pointer-events-none disabled:opacity-40"
              >
                <Undo2 className="size-[15px]" strokeWidth={2} aria-hidden />
              </button>
              <button
                type="button"
                title={t('modeler.canvas.redo')}
                aria-label={t('modeler.canvas.redo')}
                disabled={!history.canRedo}
                onClick={() => modeler?.get('commandStack').redo()}
                className="flex size-[30px] items-center justify-center rounded-full text-muted-foreground hover:bg-border disabled:pointer-events-none disabled:opacity-40"
              >
                <Redo2 className="size-[15px]" strokeWidth={2} aria-hidden />
              </button>
            </div>
          ) : null}
          <button
            type="button"
            title={panelOpen ? t('modeler.canvas.hidePanel') : t('modeler.canvas.showPanel')}
            onClick={() => setPanelOpen((open) => !open)}
            className="flex size-9 items-center justify-center rounded-[10px] border border-border bg-card shadow-sm"
          >
            {panelOpen ? (
              <PanelRightClose className="size-[15px] text-muted-foreground" strokeWidth={2} />
            ) : (
              <PanelRightOpen className="size-[15px] text-muted-foreground" strokeWidth={2} />
            )}
          </button>
        </div>
        {editorSession ? (
          <Suspense fallback={null}>
            <EditorDialog session={editorSession} onClose={() => setEditorSession(null)} />
          </Suspense>
        ) : null}
        {formEditorSession ? (
          <Suspense fallback={null}>
            <FormSchemaEditor session={formEditorSession} onClose={() => setFormEditorSession(null)} />
          </Suspense>
        ) : null}
        {callActivitySearchSession ? (
          <CallActivitySearchDialog
            session={callActivitySearchSession}
            onClose={() => setCallActivitySearchSession(null)}
          />
        ) : null}
      </div>
      <div
        ref={panelRef}
        className={panelOpen ? 'w-80 flex-none overflow-y-auto border-l border-border' : 'w-0 overflow-hidden'}
      />
    </div>
  );
});
