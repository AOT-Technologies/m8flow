// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from 'node:fs';

import { expect, test } from '@playwright/test';

import { editorCredentials, useSession } from './helpers/auth';
import { newStamp, setModelStatus, setPrimaryFile, useActiveCatalog } from './helpers/mockCatalog';
import { openPropertiesPanelGroup, selectElement } from './helpers/diagram';
import { readProcessModelFile, seedProcessModelFile } from './helpers/seedFixture';
import { waitForInstancePage, waitForStatus } from './helpers/processFlow';

const groupId = `e2e-call-mapping-${newStamp()}`;
const modelId = 'customer-intake';
const childModelId = 'eligibility-check';
// Keep the process ID unique across the baseline catalog and any process
// models left by an interrupted E2E run. Called-process lookup is tenant-wide.
const childProcessId = `Process_customer_eligibility_${newStamp()}`;
const modelRoute = `${groupId}:${modelId}`;
const childModelRoute = `${groupId}:${childModelId}`;

const catalog = useActiveCatalog(
  test,
  { id: groupId, name: `E2E Call Activity Mapping ${newStamp()}` },
  [
    { id: childModelId, name: 'Eligibility Check Child', status: 'draft', files: false, instance: false },
    { id: modelId, name: 'Customer Intake Mapping', status: 'draft', files: false, instance: false },
  ],
);

test('Call Activity mapping sample workflow passes only its mapped data and completes', async ({ page }) => {
  test.setTimeout(180_000);
  await useSession(page, editorCredentials());

  const bpmnFileName = 'Call Activity Data Mapping.bpmn';
  const childFileName = 'Eligibility Check Child.bpmn';
  const childBpmn = readFileSync(
    new URL('../../m8flow-backend/sample_templates/Eligibility Check Child.bpmn', import.meta.url),
    'utf-8',
  ).replace('id="Process_customer_eligibility"', `id="${childProcessId}"`);
  const bpmn = readFileSync(
    new URL('../../m8flow-backend/sample_templates/Call Activity Data Mapping.bpmn', import.meta.url),
    'utf-8',
  );
  // Start without mappings so this exercises creating them in the modeler,
  // rather than only preserving mappings already present in imported XML.
  const unmappedBpmn = bpmn.replace(
    /(<bpmn:callActivity id="eligibilityCall"[\s\S]*?>)[\s\S]*?(<\/bpmn:callActivity>)/,
    '$1$2',
  ).replace('calledElement="Process_customer_eligibility"', 'calledElement=""');
  expect(unmappedBpmn).not.toContain('id="mapCustomerName"');
  expect(unmappedBpmn).not.toContain('id="mapEligibilityResult"');
  await seedProcessModelFile(page, childFileName, childBpmn, childModelRoute);
  await setPrimaryFile(page, childModelRoute, childFileName);

  // The child template should arrive with its task-level Input/Output
  // Management rows already named to match the parent mapping contract.
  await page.goto(`/processes/${childModelRoute}/modeler/${encodeURIComponent(childFileName)}`);
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await selectElement(page, 'checkEligibility');
  const childIo = await openPropertiesPanelGroup(page, 'ioProperties');
  await childIo.getByText('Inputs', { exact: true }).click();
  await expect(childIo.getByText('applicantName', { exact: true })).toBeVisible();
  await childIo.getByText('Outputs', { exact: true }).click();
  await expect(childIo.getByText('decision', { exact: true })).toBeVisible();

  await setModelStatus(page, childModelRoute, 'published');
  await seedProcessModelFile(page, bpmnFileName, unmappedBpmn, modelRoute);
  await setPrimaryFile(page, modelRoute, bpmnFileName);

  // The child is a separately published model, so the editor resolves its
  // declared inputs and outputs through the Called Element process search.
  await page.goto(`/processes/${modelRoute}/modeler/${encodeURIComponent(bpmnFileName)}`);
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await selectElement(page, 'eligibilityCall');

  const calledElement = await openPropertiesPanelGroup(page, 'called_element');
  await calledElement.getByRole('button', { name: 'Search', exact: true }).click();
  const processSearch = page.getByRole('dialog', { name: 'Search process models' });
  // The catalog can contain multiple models with this display name. Select
  // the BPMN process declared in the child template rather than relying on
  // display-name uniqueness.
  const childFileResponse = page.waitForResponse((response) =>
    response.url().includes(encodeURIComponent(childFileName)) && response.request().method() === 'GET',
  );
  await processSearch.getByRole('button', { name: new RegExp(`${childProcessId}$`) }).click();
  const childFile = await childFileResponse;
  expect(childFile.ok(), `Could not load called child BPMN: ${childFile.status()}`).toBe(true);
  const childXml = await childFile.text();
  expect(childXml).toContain(`id="${childProcessId}"`);
  expect(childXml).toContain('name="applicantName"');
  expect(childXml).toContain('name="decision"');

  await openPropertiesPanelGroup(page, 'call_activity_data_mappings');
  const inputMappings = await openPropertiesPanelGroup(page, 'call_activity_input_mappings');
  await expect(inputMappings.getByTitle('Create new list item')).toBeEnabled();
  await inputMappings.getByTitle('Create new list item').click();
  await inputMappings.getByLabel('Parent value ID 1').fill('customerName');
  await inputMappings.getByLabel('Child input name 1').selectOption({ label: 'applicantName' });
  // Each mapping editor renders beside its panel group, so locate the editor
  // roots directly rather than assuming they are nested inside the group DOM.
  const inputMappingEditor = page.locator('.m8flow-call-mapping-list').nth(0);
  const saveInputMappings = inputMappingEditor.getByRole('button', { name: 'Save mappings', exact: true });
  await expect(saveInputMappings).toBeVisible();
  await saveInputMappings.click();
  await expect(saveInputMappings).toHaveCount(0);

  const outputMappings = await openPropertiesPanelGroup(page, 'call_activity_output_mappings');
  await outputMappings.getByTitle('Create new list item').click();
  await outputMappings.getByLabel('Child output name 1').selectOption({ label: 'decision' });
  await outputMappings.getByLabel('Parent value ID 1').fill('eligibilityResult');
  const outputMappingEditor = page.locator('.m8flow-call-mapping-list').nth(1);
  const saveOutputMappings = outputMappingEditor.getByRole('button', { name: 'Save mappings', exact: true });
  await expect(saveOutputMappings).toBeVisible();
  await saveOutputMappings.click();
  await expect(saveOutputMappings).toHaveCount(0);

  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  const savedBpmn = await readProcessModelFile(page, bpmnFileName, modelRoute);
  expect(savedBpmn).toContain('<bpmn:sourceRef>customerName</bpmn:sourceRef>');
  expect(savedBpmn).toContain('<bpmn:targetRef>eligibilityResult</bpmn:targetRef>');

  // Reload and confirm the authored links round-trip before executing them.
  await page.reload();
  await expect(page.getByText('Saved', { exact: true })).toBeVisible();
  await selectElement(page, 'eligibilityCall');
  await openPropertiesPanelGroup(page, 'call_activity_data_mappings');
  const reloadedInputs = await openPropertiesPanelGroup(page, 'call_activity_input_mappings');
  await expect(reloadedInputs.getByLabel('Parent value ID 1')).toHaveValue('customerName');
  await expect(reloadedInputs.getByLabel('Child input name 1')).toHaveValue('applicantName');
  const reloadedOutputs = await openPropertiesPanelGroup(page, 'call_activity_output_mappings');
  await expect(reloadedOutputs.getByLabel('Child output name 1')).toHaveValue('decision');
  await expect(reloadedOutputs.getByLabel('Parent value ID 1')).toHaveValue('eligibilityResult');

  await setModelStatus(page, modelRoute, 'published');
  await page.reload();
  await expect(page.getByRole('button', { name: 'Start process', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Start process', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Start a collaboration participant' })).toHaveCount(0);
  const instanceId = await waitForInstancePage(page);
  catalog.instances.push(instanceId);
  const completed = await waitForStatus(page, instanceId, 'complete');

  // The BPMN's parent and child script tasks assert the renamed input, mapped
  // output, and isolation of the unmapped parent and child values. Completion
  // therefore proves the whole sample path ran successfully.
  expect(completed.process_model_identifier).toBe(modelRoute.replace(':', '/'));
  expect(completed.error_message).toBeNull();
});
