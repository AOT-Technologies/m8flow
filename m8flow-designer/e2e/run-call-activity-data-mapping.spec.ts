import { readFileSync } from 'node:fs';

import { expect, test } from '@playwright/test';

import { editorCredentials, useSession } from './helpers/auth';
import { newStamp, setModelStatus, setPrimaryFile, startMockInstance, useActiveCatalog } from './helpers/mockCatalog';
import { openPropertiesPanelGroup, selectElement } from './helpers/diagram';
import { readProcessModelFile, seedProcessModelFile } from './helpers/seedFixture';
import { waitForStatus } from './helpers/processFlow';

const groupId = `e2e-call-mapping-${newStamp()}`;
const modelId = 'customer-intake';
const modelRoute = `${groupId}:${modelId}`;

const catalog = useActiveCatalog(
  test,
  { id: groupId, name: `E2E Call Activity Mapping ${newStamp()}` },
  [{ id: modelId, name: 'Customer Intake Mapping', status: 'draft', files: false, instance: false }],
);

test('Call Activity mapping sample workflow passes only its mapped data and completes', async ({ page }) => {
  test.setTimeout(120_000);
  await useSession(page, editorCredentials());

  const bpmnFileName = 'Call Activity Data Mapping.bpmn';
  const bpmn = readFileSync(
    new URL('../../m8flow-backend/sample_templates/Call Activity Data Mapping.bpmn', import.meta.url),
    'utf-8',
  );
  // Start without mappings so this exercises creating them in the modeler,
  // rather than only preserving mappings already present in imported XML.
  const unmappedBpmn = bpmn.replace(
    /(<bpmn:callActivity id="eligibilityCall"[\s\S]*?>)[\s\S]*?(<\/bpmn:callActivity>)/,
    '$1$2',
  );
  expect(unmappedBpmn).not.toContain('id="mapCustomerName"');
  expect(unmappedBpmn).not.toContain('id="mapEligibilityResult"');
  await seedProcessModelFile(page, bpmnFileName, unmappedBpmn, modelRoute);
  await setPrimaryFile(page, modelRoute, bpmnFileName);

  // Both related processes live in the same BPMN file, so the editor reads
  // the child declarations directly and offers them in the mapping controls.
  await page.goto(`/processes/${modelRoute}/modeler/${encodeURIComponent(bpmnFileName)}`);
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await selectElement(page, 'eligibilityCall');

  const inputMappings = await openPropertiesPanelGroup(page, 'call_activity_input_mappings');
  await inputMappings.getByRole('button', { name: 'Add mapping', exact: true }).click();
  await inputMappings.getByLabel('Parent value ID 1').fill('customerName');
  await inputMappings.getByLabel('Child input name 1').selectOption({ label: 'applicantName' });
  await inputMappings.getByRole('button', { name: 'Save mappings', exact: true }).click();

  const outputMappings = await openPropertiesPanelGroup(page, 'call_activity_output_mappings');
  await outputMappings.getByRole('button', { name: 'Add mapping', exact: true }).click();
  await outputMappings.getByLabel('Child output name 1').selectOption({ label: 'decision' });
  await outputMappings.getByLabel('Parent value ID 1').fill('eligibilityResult');
  await outputMappings.getByRole('button', { name: 'Save mappings', exact: true }).click();

  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();

  // Reload and confirm the authored links round-trip before executing them.
  await page.reload();
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await selectElement(page, 'eligibilityCall');
  const reloadedInputs = await openPropertiesPanelGroup(page, 'call_activity_input_mappings');
  await expect(reloadedInputs.getByLabel('Parent value ID 1')).toHaveValue('customerName');
  await expect(reloadedInputs.getByLabel('Child input name 1')).toHaveValue('applicantName');
  const reloadedOutputs = await openPropertiesPanelGroup(page, 'call_activity_output_mappings');
  await expect(reloadedOutputs.getByLabel('Child output name 1')).toHaveValue('decision');
  await expect(reloadedOutputs.getByLabel('Parent value ID 1')).toHaveValue('eligibilityResult');

  const savedBpmn = await readProcessModelFile(page, bpmnFileName, modelRoute);
  expect(savedBpmn).toContain('<bpmn:sourceRef>customerName</bpmn:sourceRef>');
  expect(savedBpmn).toContain('<bpmn:targetRef>eligibilityResult</bpmn:targetRef>');

  await setModelStatus(page, modelRoute, 'published');

  const instanceId = await startMockInstance(page, modelRoute, {
    bpmn_process_id: 'Process_customer_intake',
  });
  catalog.instances.push(instanceId);
  const completed = await waitForStatus(page, instanceId, 'complete');

  // The BPMN's parent and child script tasks assert the renamed input, mapped
  // output, and isolation of the unmapped parent and child values. Completion
  // therefore proves the whole sample path ran successfully.
  expect(completed.process_model_identifier).toBe(modelRoute.replace(':', '/'));
  expect(completed.error_message).toBeNull();
});
