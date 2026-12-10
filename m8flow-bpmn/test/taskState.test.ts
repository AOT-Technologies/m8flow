// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';
import {
  applyTaskStateMarkers,
  isFlowTaken,
  resolveElementStates,
  taskStateLegendModule,
} from '../lib/features/taskState';

describe('resolveElementStates', () => {
  it('maps Spiff states and leaves not-reached states neutral', () => {
    const states = resolveElementStates([
      { bpmn_identifier: 'Start', state: 'COMPLETED' },
      { bpmn_identifier: 'Review', state: 'READY' },
      { bpmn_identifier: 'Sub', state: 'STARTED' },
      { bpmn_identifier: 'Timer', state: 'WAITING' },
      { bpmn_identifier: 'End', state: 'FUTURE' },
      { bpmn_identifier: 'Gw', state: 'LIKELY' },
    ]);
    expect(Object.fromEntries(states)).toEqual({
      Start: 'completed',
      Review: 'ready',
      Sub: 'ready',
      Timer: 'waiting',
    });
  });

  it.each([
    [['COMPLETED', 'READY', 'COMPLETED'], 'ready'],
    [['COMPLETED', 'WAITING'], 'waiting'],
    [['CANCELLED', 'COMPLETED'], 'completed'],
  ])('keeps the most live of %j for one element', (rows, expected) => {
    const states = resolveElementStates(rows.map((state) => ({ bpmn_identifier: 'Loop', state })));
    expect(states.get('Loop')).toBe(expected);
  });
});

describe('isFlowTaken', () => {
  it.each([
    ['completed', 'completed', true],
    ['completed', 'ready', true],
    ['completed', 'waiting', true],
    ['completed', 'error', true],
    ['completed', 'cancelled', false],
    ['completed', undefined, false],
    ['ready', 'completed', false],
    [undefined, 'ready', false],
  ] as const)('%s -> %s is %s', (source, target, expected) => {
    expect(isFlowTaken(source, target)).toBe(expected);
  });
});

describe('applyTaskStateMarkers', () => {
  function fakeViewer(elements: any[]) {
    const markers: [string, string][] = [];
    const byId = new Map(elements.map((element) => [element.id, element]));
    const services: Record<string, unknown> = {
      canvas: { addMarker: (id: string, className: string) => markers.push([id, className]) },
      elementRegistry: {
        get: (id: string) => byId.get(id),
        filter: (fn: (element: any) => boolean) => elements.filter(fn),
      },
    };
    return { viewer: { get: (name: string) => services[name] }, markers };
  }

  it('marks reached elements, highlights only taken flows, skips unknown ids', () => {
    const start = { id: 'Start', type: 'bpmn:StartEvent' };
    const review = { id: 'Review', type: 'bpmn:UserTask' };
    const end = { id: 'End', type: 'bpmn:EndEvent' };
    const { viewer, markers } = fakeViewer([
      start,
      review,
      end,
      { id: 'F1', type: 'bpmn:SequenceFlow', source: start, target: review },
      { id: 'F2', type: 'bpmn:SequenceFlow', source: review, target: end },
    ]);

    applyTaskStateMarkers(viewer, [
      { bpmn_identifier: 'Start', state: 'COMPLETED' },
      { bpmn_identifier: 'Review', state: 'READY' },
      { bpmn_identifier: 'End', state: 'FUTURE' },
      { bpmn_identifier: 'Missing', state: 'COMPLETED' },
    ]);

    expect(markers).toEqual([
      ['Start', 'm8flow-bpmn-task-completed'],
      ['Review', 'm8flow-bpmn-task-ready'],
      ['F1', 'm8flow-bpmn-flow-taken'],
    ]);
  });

  it('treats STARTED as ready only for call activities and sub-processes', () => {
    const typed = (id: string, type: string) => ({
      id,
      type,
      businessObject: { $instanceOf: (t: string) => t === type },
    });
    const { viewer, markers } = fakeViewer([
      typed('Call', 'bpmn:CallActivity'),
      typed('Sub', 'bpmn:SubProcess'),
      typed('MiTask', 'bpmn:UserTask'),
      typed('MiCatch', 'bpmn:ReceiveTask'),
    ]);

    applyTaskStateMarkers(viewer, [
      { bpmn_identifier: 'Call', state: 'STARTED' },
      { bpmn_identifier: 'Sub', state: 'STARTED' },
      // Multi-instance parents are STARTED; their child rows carry the real state.
      { bpmn_identifier: 'MiTask', state: 'STARTED' },
      { bpmn_identifier: 'MiTask', state: 'COMPLETED' },
      { bpmn_identifier: 'MiCatch', state: 'STARTED' },
      { bpmn_identifier: 'MiCatch', state: 'WAITING' },
      // Stale id: no diagram element, so isAny gets undefined and must not throw.
      { bpmn_identifier: 'Missing', state: 'STARTED' },
    ]);

    expect(markers).toEqual([
      ['Call', 'm8flow-bpmn-task-ready'],
      ['Sub', 'm8flow-bpmn-task-ready'],
      ['MiTask', 'm8flow-bpmn-task-completed'],
      ['MiCatch', 'm8flow-bpmn-task-waiting'],
    ]);
  });
});

describe('task state legend', () => {
  function mountLegend(translate: (template: string) => string = (template) => template) {
    const container = document.createElement('div');
    const handlers = new Map<string, (event?: unknown) => void>();
    const Legend = taskStateLegendModule.m8flowTaskStateLegend[1] as any;
    new Legend(
      { getContainer: () => container },
      { on: (event: string, handler: (event?: unknown) => void) => handlers.set(event, handler) },
      translate,
    );
    return { container, fire: (event: string, payload?: unknown) => handlers.get(event)?.(payload) };
  }

  it('shows a swatch per state plus not-reached and path-taken rows', () => {
    const { container } = mountLegend();

    const rows = Array.from(container.querySelectorAll('.m8flow-bpmn-legend-row')).map((row) => row.textContent);
    expect(rows).toEqual(['Completed', 'Ready', 'Waiting', 'Error', 'Cancelled', 'Not reached', 'Path taken']);
    const swatches = Array.from(container.querySelectorAll('.m8flow-bpmn-legend-swatch')).map((s) => s.className);
    expect(swatches).toEqual([
      'm8flow-bpmn-legend-swatch m8flow-bpmn-legend-swatch-completed',
      'm8flow-bpmn-legend-swatch m8flow-bpmn-legend-swatch-ready',
      'm8flow-bpmn-legend-swatch m8flow-bpmn-legend-swatch-waiting',
      'm8flow-bpmn-legend-swatch m8flow-bpmn-legend-swatch-error',
      'm8flow-bpmn-legend-swatch m8flow-bpmn-legend-swatch-cancelled',
      'm8flow-bpmn-legend-swatch',
    ]);
  });

  it('translates the legend and re-translates on i18n.changed', () => {
    let dictionary: Record<string, string> = { 'Task state': 'Aufgabenstatus', Completed: 'Abgeschlossen' };
    const { container, fire } = mountLegend((template) => dictionary[template] ?? template);
    const title = () => container.querySelector('.m8flow-bpmn-legend-title')?.textContent;
    const firstRow = () => container.querySelector('.m8flow-bpmn-legend-row')?.textContent;

    expect(title()).toBe('Aufgabenstatus');
    expect(firstRow()).toBe('Abgeschlossen');

    dictionary = {};
    fire('i18n.changed');
    expect(title()).toBe('Task state');
    expect(firstRow()).toBe('Completed');
    expect(container.querySelectorAll('.m8flow-bpmn-legend')).toHaveLength(1);
  });

  it('starts open and minimizes / reopens from the title button', () => {
    let dictionary: Record<string, string> = {};
    const { container, fire } = mountLegend((template) => dictionary[template] ?? template);
    const legend = container.querySelector('.m8flow-bpmn-legend') as HTMLElement;
    const toggle = () => container.querySelector('.m8flow-bpmn-legend-title') as HTMLButtonElement;

    expect(legend.classList.contains('m8flow-bpmn-legend--collapsed')).toBe(false);
    expect(toggle().getAttribute('aria-expanded')).toBe('true');
    expect(toggle().title).toBe('Minimize');

    toggle().click();
    expect(legend.classList.contains('m8flow-bpmn-legend--collapsed')).toBe(true);
    expect(toggle().getAttribute('aria-expanded')).toBe('false');
    expect(toggle().title).toBe('Expand');

    // A language switch keeps it minimized.
    dictionary = { Expand: 'Erweitern' };
    fire('i18n.changed');
    expect(legend.classList.contains('m8flow-bpmn-legend--collapsed')).toBe(true);
    expect(toggle().title).toBe('Erweitern');

    toggle().click();
    expect(legend.classList.contains('m8flow-bpmn-legend--collapsed')).toBe(false);
  });

  it('minimizes in expanded view and restores the previous state on exit', () => {
    const { container, fire } = mountLegend();
    const legend = container.querySelector('.m8flow-bpmn-legend') as HTMLElement;
    const isCollapsed = () => legend.classList.contains('m8flow-bpmn-legend--collapsed');
    const toggle = () => container.querySelector('.m8flow-bpmn-legend-title') as HTMLButtonElement;

    fire('m8flow.expand.changed', { expanded: true });
    expect(isCollapsed()).toBe(true);
    toggle().click();
    expect(isCollapsed()).toBe(false);
    fire('m8flow.expand.changed', { expanded: false });
    expect(isCollapsed()).toBe(false);

    // Minimized before expanding stays minimized after leaving.
    toggle().click();
    fire('m8flow.expand.changed', { expanded: true });
    fire('m8flow.expand.changed', { expanded: false });
    expect(isCollapsed()).toBe(true);
  });

  it('on leaving expanded view restores the state from before expanding, not changes made while expanded', () => {
    const { container, fire } = mountLegend();
    const legend = container.querySelector('.m8flow-bpmn-legend') as HTMLElement;
    const isCollapsed = () => legend.classList.contains('m8flow-bpmn-legend--collapsed');
    const toggle = () => container.querySelector('.m8flow-bpmn-legend-title') as HTMLButtonElement;

    // Open before expanding; reopened then minimized again while expanded.
    fire('m8flow.expand.changed', { expanded: true });
    toggle().click();
    toggle().click();
    expect(isCollapsed()).toBe(true);
    fire('m8flow.expand.changed', { expanded: false });
    expect(isCollapsed()).toBe(false);
  });

  it('renders translated labels as text, not markup', () => {
    const { container } = mountLegend((template) => (template === 'Completed' ? '<b>x</b>' : template));
    expect(container.querySelector('b')).toBeNull();
  });
});
