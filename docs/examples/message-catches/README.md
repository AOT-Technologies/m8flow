<!--
SPDX-FileCopyrightText: 2026 AOT Technologies
SPDX-License-Identifier: Apache-2.0
-->

# Try the message catch samples

Small process models that wait for a message and have no correlation key. The sender names the process instance instead.

## Run a sample

You need `editor` or `tenant-admin` to add a model, and by default `tenant-admin` to send a message.

1. On **Processes**, click **New process model** and create a model.
2. Under **Files**, click **Add file**, select the type **Upload**, and choose the sample's `.bpmn` file.
3. In the modeler, click **Set as primary**, then **Publish**.
4. Click **Start process** and note the process instance ID.
5. Send the message with `POST /v1.0/m8flow/messages/correlate`. See [External BPMN message delivery](../../reference/http-api.md#external-bpmn-message-delivery).

```json
{
  "messageName": "Certificat reçu",
  "deliveryId": "certificate-1",
  "processInstanceId": 123,
  "payload": { "certificateNo": "C-889" }
}
```

Use a new `deliveryId` for each message. The same ID with the same content returns the first result and doesn't deliver twice.

For `called-certificate.bpmn`, first publish `called-certificate-child.bpmn` as its own process model. Send the message to the parent's instance ID.

## Messages

| Message name | Payload |
|---|---|
| `Certificat reçu` | `{"certificateNo": "C-889"}` |
| `Honoraires reçus` | `{"amount": 100}` |
| `Demande annulée` | `{"reason": "withdrawn"}` |
| `Note ajoutée` | `{"text": "Call the client"}` |
| `Rapport mensuel reçu` | `{"status": "fine"}` |

## What each sample shows

The next task shows the payload in its instructions.

| Sample | Message | Result |
|---|---|---|
| [`certificate-received`](certificate-received.bpmn) | `Certificat reçu` | The process moves to **Check certificate** |
| [`withdraw-during-review`](withdraw-during-review.bpmn) | `Demande annulée` | The boundary event cancels **Review request** and opens **Close request** |
| [`fees-during-review`](fees-during-review.bpmn) | `Honoraires reçus` | **Review request** stays open. Each message opens another **Record fees** |
| [`cancel-request`](cancel-request.bpmn) | `Demande annulée` | The event sub-process cancels the open task, whichever it is |
| [`notes-during-request`](notes-during-request.bpmn) | `Note ajoutée` | The open task stays. Each message opens another **Read note** |
| [`film-tax-request`](film-tax-request.bpmn) | All but the last two | A catch in a sub-process, a boundary event and a cancel event sub-process in one process |
| [`monthly-report`](monthly-report.bpmn) | `Rapport mensuel reçu` | A loop that waits twice, for one message each time |
| [`called-certificate`](called-certificate.bpmn) | `Certificat reçu` | The called process receives it |
| [`receive-task-same-name`](receive-task-same-name.bpmn) | `Certificat reçu` | A Receive Task also works without `processInstanceId`, if only one is waiting |

## Messages that are refused

| What you do | Result |
|---|---|
| Leave out `processInstanceId` for any sample but the last one | 400 |
| Send a message that the instance isn't waiting for, or send to a suspended or finished instance | 409 `invalid_state` |
| Send `Certificat reçu` to [`same-message-twice`](same-message-twice.bpmn), where two branches wait for it | 409 `ambiguous_message_correlation`, and nothing moves |
| Save [`missing-message`](missing-message.bpmn), whose event has no message | The save fails and names the event |
