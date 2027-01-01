<!--
SPDX-FileCopyrightText: 2026 AOT Technologies
SPDX-License-Identifier: Apache-2.0
-->

# Try the business key samples

A business key is your own ID for the work, such as an order number. While an instance with that key is unfinished, m8flow refuses a second start of the same process. These small process models show how that works. For the rules, see [Business keys](../../reference/http-api.md#business-keys).

## Run a sample

You need a role that can edit process models: `editor` or `tenant-admin`.

1. On **Processes**, click **New process model** and create a model.
2. Under **Files**, click **Add file**, select the type **Upload**, and choose the sample's `.bpmn` file.
3. In the modeler, click **Set as primary**, then **Publish**.
4. Start the process with a key. The **Start process** button doesn't ask for one, so use the API. Replace the token and the model ID:

   ```bash
   curl -X POST "http://localhost:6840/v1.0/process-instances" \
       -H "Authorization: Bearer <token>" \
       -H "Content-Type: application/json" \
       -H "X-M8FLOW-Business-Key: ORD-1001" \
       -d '{"process_model_identifier": "<process-model-id>"}'
   ```

5. Send the same request again and compare the result with the table.
6. On **Process Instances**, search for `ORD-1001`.

To see a variable that a script set, open the process instance and click the script task on the diagram.

## What to expect

| Sample | First start | Same key again |
|---|---|---|
| [`order-approval`](order-approval.bpmn) | Waits at **Approve order**. The script has copied the key into `order_reference`. | HTTP 409 with the first instance's ID. After you complete or terminate that instance, it starts a new one. |
| [`order-finishes-at-once`](order-finishes-at-once.bpmn) | Completes before you get the response. | Starts a new instance, because the first one has already freed the key. |
| [`order-fails-at-start`](order-fails-at-start.bpmn) | HTTP 422. The instance stays in **Error**, because the script uses the variable `price`, which isn't set. | HTTP 409 until you terminate the failed instance. |
| [`key-is-read-only`](key-is-read-only.bpmn) | Waits at **Check the key**. A script tried to change the key, but `key_after_change` still has the original. | HTTP 409. |
| [`route-by-key`](route-by-key.bpmn) | A key that begins with `VIP-` goes to **Handle VIP order**. Any other key, or none, goes to **Handle normal order**. | HTTP 409. |
| [`order-payment`](order-payment.bpmn) *online* | Sends `Idempotency-Key: ORD-1001-ChargeCard` to `httpbin.org`, a test service that returns the request it got. Then waits at **Check payment**. Needs a key, or the task fails. | HTTP 409. |

Two different models can use the same key at the same time, and so can two tenants. Without a key, you can start any of the samples except `order-payment` as often as you like.
