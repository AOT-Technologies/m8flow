// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

// @ts-nocheck
/**
 * M8Flow DMN Modeler distribution — camunda-bpmn-js shaped (stock dmn-js
 * chrome plus BPMN-matching DRD zoom; no DMN mockup). Host supplies
 * container + properties panel parent.
 *
 *   import DmnModeler from 'm8flow-bpmn/lib/DmnModeler';
 *   new DmnModeler({
 *     container,
 *     propertiesPanel: { parent },
 *     keyboard: { bindTo: document },
 *   });
 */
import BaseDmnModeler from 'dmn-js/lib/Modeler';
import {
  DmnPropertiesPanelModule,
  DmnPropertiesProviderModule,
} from 'dmn-js-properties-panel';

import { canvasI18nModule } from './features/canvasI18n';
import { decisionTableI18nModule, expressionViewI18nModule } from './features/dmnViewI18n';
import { propertiesPanelI18nModule } from './features/propertiesPanelI18n';
import { zoomControlsModule } from './features/zoomControls';

import 'dmn-js/dist/assets/diagram-js.css';
import 'dmn-js/dist/assets/dmn-js-decision-table-controls.css';
import 'dmn-js/dist/assets/dmn-js-decision-table.css';
import 'dmn-js/dist/assets/dmn-js-drd.css';
import 'dmn-js/dist/assets/dmn-js-literal-expression.css';
import 'dmn-js/dist/assets/dmn-js-shared.css';
import 'dmn-js/dist/assets/dmn-font/css/dmn-embedded.css';
import '@bpmn-io/properties-panel/assets/properties-panel.css';
import './assets/dmn.css';

/**
 * `class ... extends`, not `inherits()` + `.call(this)`: dmn-js's own Modeler
 * is an ES class, which throws "Class constructor Modeler cannot be invoked
 * without 'new'" when called as a plain function (the throw landed
 * in DmnCanvas's mount effect and blanked the whole modeler page). Modeler.ts
 * (BPMN) still uses `inherits` because bpmn-js's Modeler is prototype-based
 * and its `_modules` override needs it.
 *
 * @param {Record<string, any>} [options]
 */
export default class DmnModeler extends BaseDmnModeler {
  constructor(options = {}) {
    const { propertiesPanel, drd, decisionTable, literalExpression, boxedExpression, ...rest } = options;
    // Host modules go last, so a host `translate` override wins in DI.
    const withModules = (modules, view = {}) => ({
      ...view,
      additionalModules: [...modules, ...(view.additionalModules ?? [])],
    });

    super({
      ...rest,
      decisionTable: withModules([decisionTableI18nModule], decisionTable),
      literalExpression: withModules([expressionViewI18nModule], literalExpression),
      boxedExpression: withModules([expressionViewI18nModule], boxedExpression),
      drd: {
        ...drd,
        propertiesPanel: drd?.propertiesPanel ?? propertiesPanel,
        additionalModules: [
          DmnPropertiesPanelModule,
          DmnPropertiesProviderModule,
          propertiesPanelI18nModule,
          canvasI18nModule,
          zoomControlsModule,
          ...(drd?.additionalModules ?? []),
        ],
      },
    });
  }
}
