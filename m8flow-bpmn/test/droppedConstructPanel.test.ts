// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import {
  DROPPED_CONSTRUCT_NOTICE_GROUP_ID,
  classifyDroppedConstruct,
  stripDroppedPanelGroups,
} from '../lib/features/droppedConstructPanel';

describe('classifyDroppedConstruct', () => {
  it('accepts data stores and classifies unsupported event subprocesses', () => {
    expect(classifyDroppedConstruct({ type: 'bpmn:DataStoreReference' })).toBeNull();
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:SubProcess',
        businessObject: { triggeredByEvent: true },
      }),
    ).toBe('eventSubprocess');
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:SubProcess',
        businessObject: { triggeredByEvent: false },
      }),
    ).toBeNull();
  });

  it('accepts error, escalation and non-interrupting timer event subprocesses', () => {
    const eventSubprocess = (...starts: Record<string, unknown>[]) => ({
      type: 'bpmn:SubProcess',
      businessObject: {
        triggeredByEvent: true,
        flowElements: starts.map((start) => ({ $type: 'bpmn:StartEvent', ...start })),
      },
    });
    const timer = { $type: 'bpmn:TimerEventDefinition' };
    const error = { $type: 'bpmn:ErrorEventDefinition' };
    const escalation = { $type: 'bpmn:EscalationEventDefinition' };
    const nonInterruptingTimer = { isInterrupting: false, eventDefinitions: [timer] };
    expect(classifyDroppedConstruct(eventSubprocess(nonInterruptingTimer))).toBeNull();
    expect(classifyDroppedConstruct(eventSubprocess(nonInterruptingTimer, nonInterruptingTimer))).toBeNull();
    expect(classifyDroppedConstruct(eventSubprocess({ isInterrupting: true, eventDefinitions: [error] }))).toBeNull();
    expect(
      classifyDroppedConstruct(eventSubprocess({ isInterrupting: true, eventDefinitions: [escalation] })),
    ).toBeNull();
    expect(
      classifyDroppedConstruct(eventSubprocess({ isInterrupting: false, eventDefinitions: [escalation] })),
    ).toBeNull();
    expect(
      classifyDroppedConstruct(eventSubprocess(nonInterruptingTimer, { isInterrupting: true, eventDefinitions: [error] })),
    ).toBeNull();
    expect(classifyDroppedConstruct(eventSubprocess({ isInterrupting: true, eventDefinitions: [timer] }))).toBe(
      'eventSubprocess',
    );
    expect(
      classifyDroppedConstruct(
        eventSubprocess({ isInterrupting: true, eventDefinitions: [{ $type: 'bpmn:SignalEventDefinition' }] }),
      ),
    ).toBe('eventSubprocess');
    expect(
      classifyDroppedConstruct(eventSubprocess({ isInterrupting: true, eventDefinitions: [error, escalation] })),
    ).toBe('eventSubprocess');
  });

  it('leaves call activity and multi-instance unclassified', () => {
    expect(classifyDroppedConstruct({ type: 'bpmn:CallActivity', businessObject: {} })).toBeNull();
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:ScriptTask',
        businessObject: { loopCharacteristics: { $type: 'bpmn:MultiInstanceLoopCharacteristics' } },
      }),
    ).toBeNull();
  });

  it('classifies message events and compensation events', () => {
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:StartEvent',
        businessObject: { eventDefinitions: [{ $type: 'bpmn:MessageEventDefinition' }] },
      }),
    ).toBe('message');
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:StartEvent',
        businessObject: { eventDefinitions: [{ $type: 'bpmn:CompensateEventDefinition' }] },
      }),
    ).toBe('compensate');
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:BoundaryEvent',
        businessObject: { eventDefinitions: [{ $type: 'bpmn:CompensateEventDefinition' }] },
      }),
    ).toBeNull();
  });

  it('leaves keep-scope elements unclassified', () => {
    expect(classifyDroppedConstruct({ type: 'bpmn:UserTask', businessObject: {} })).toBeNull();
    expect(classifyDroppedConstruct({ type: 'bpmn:SendTask', businessObject: {} })).toBeNull();
    expect(
      classifyDroppedConstruct({
        type: 'bpmn:UserTask',
        businessObject: { loopCharacteristics: { $type: 'bpmn:StandardLoopCharacteristics' } },
      }),
    ).toBeNull();
  });
});

describe('stripDroppedPanelGroups', () => {
  it('strips correlation groups and preserves supported construct groups', () => {
    const groups = [
      { id: 'general' },
      { id: 'called_element' },
      { id: 'custom-datastore-properties' },
      { id: 'correlation_properties' },
      { id: 'multiInstance' },
      { id: 'messages' },
    ];
    expect(stripDroppedPanelGroups(groups, { type: 'bpmn:UserTask', businessObject: {} }).map((g) => g.id)).toEqual([
      'general',
      'called_element',
      'custom-datastore-properties',
      'multiInstance',
      'messages',
    ]);
  });

  it('strips process-level Messages but keeps Send Task messages', () => {
    const processGroups = [{ id: 'general' }, { id: 'messages' }, { id: 'correlation_properties' }];
    expect(stripDroppedPanelGroups(processGroups, { type: 'bpmn:Process' }).map((g) => g.id)).toEqual(['general']);

    const sendGroups = [{ id: 'general' }, { id: 'messages' }];
    expect(stripDroppedPanelGroups(sendGroups, { type: 'bpmn:SendTask', businessObject: {} }).map((g) => g.id)).toEqual([
      'general',
      'messages',
    ]);
  });

  it('strips the message-event Messages group', () => {
    const groups = [{ id: 'general' }, { id: 'messages' }];
    const element = {
      type: 'bpmn:StartEvent',
      businessObject: { eventDefinitions: [{ $type: 'bpmn:MessageEventDefinition' }] },
    };
    expect(stripDroppedPanelGroups(groups, element).map((g) => g.id)).toEqual(['general']);
  });
});

describe('dropped construct notice group id', () => {
  it('is stable so the panel can replace it in place', () => {
    expect(DROPPED_CONSTRUCT_NOTICE_GROUP_ID).toBe('dropped_construct_notice');
  });
});
