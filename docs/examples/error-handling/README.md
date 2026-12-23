<!--
SPDX-FileCopyrightText: 2026 AOT Technologies
SPDX-License-Identifier: Apache-2.0
-->

# Try the error handling samples

One small process model for each way a script or service task can fail. Each one runs by itself, so you can start it and look at the result. To build the same thing in your own process, see [Handle errors in a process](../../how-to/handle-errors.md).

## Run a sample

You need a role that can edit process models: `editor` or `tenant-admin`. Samples marked *online* call `example.com`, so the connector proxy needs internet access.

1. On **Processes**, click **New process model** and create a model.
2. Under **Files**, click **Add file**, select the type **Upload**, and choose the sample's `.bpmn` file.
3. In the modeler, click **Set as primary**, then **Publish**.
4. Click **Start process**.
5. Open the process instance and click the failed task, then the event that caught the error. Both show the code, message, failed task and time.

For `called-process.bpmn`, first publish `called-process-child.bpmn` as its own process model.

## Errors that are caught

These instances end as **Complete**, and **Record what failed** has run. It reads the code and message from the variable `failure`.

| Sample | What fails | Who catches it |
|---|---|---|
| [`script-business-error`](script-business-error.bpmn) | A script raises `BpmnError("OUT_OF_STOCK", ...)` | Boundary with that code |
| [`http-error`](http-error.bpmn) *online* | The remote service answers HTTP 404, so the code is `HttpError404` | Boundary with that code |
| [`connection-failure`](connection-failure.bpmn) *online* | The connection fails, with the code `HTTP_CONNECT_ERROR` | Boundary with that code |
| [`blocked-address`](blocked-address.bpmn) | The connector refuses a private address, with the code `VALIDATION_ERROR` | Boundary without a code |
| [`connector-timeout`](connector-timeout.bpmn) *online* | The service never answers. Starting takes 30 seconds, then the code is `ConnectorTimeout` | Boundary with that code |
| [`matching-error-codes`](matching-error-codes.bpmn) | Two scripts raise two different codes | Boundary without a code, both times. The boundary with the other code doesn't react |
| [`subprocess-boundary`](subprocess-boundary.bpmn) | A script inside a sub-process | Boundary on the sub-process |
| [`called-process`](called-process.bpmn) | A script inside a called process | Boundary on the call activity |
| [`error-end-event`](error-end-event.bpmn) | A sub-process ends with an error end event | Boundary on the sub-process |
| [`error-event-subprocess`](error-event-subprocess.bpmn) | A script in the process | Error event sub-process beside it |
| [`nearest-handler`](nearest-handler.bpmn) | An error end event with two matching catchers | The event sub-process inside, not the boundary outside. The order then continues |
| [`error-moves-up`](error-moves-up.bpmn) | An error end event two levels down | The outer boundary, because the inner one has another code |

## Errors that aren't caught

These instances end as **Error**. The message is on the instance page and on the failed task. From `unknown-connector` to `script-bug`, the task also has a boundary without a code, to show that it doesn't react.

| Sample | What fails | Why nothing catches it |
|---|---|---|
| [`uncaught-error`](uncaught-error.bpmn) | An error end event | No catcher in the process |
| [`uncaught-timeout`](uncaught-timeout.bpmn) *online* | The service never answers. Starting takes 30 seconds | No catcher in the process |
| [`unknown-connector`](unknown-connector.bpmn) | The connector `crm/GetCustomer` doesn't exist | Configuration error |
| [`missing-connector-profile`](missing-connector-profile.bpmn) | The task names a connector profile that doesn't exist | Configuration error |
| [`parameter-expression-error`](parameter-expression-error.bpmn) | A parameter uses the variable `customer_url`, which isn't set | Error in the model |
| [`script-bug`](script-bug.bpmn) | A script uses the variable `price`, which isn't set | Error in the script |
| [`background-script-failure`](background-script-failure.bpmn) | A script fails after a 10-second timer, when the scheduler runs it | Error in the script. The scheduler must be running |

The 30 seconds come from `M8FLOW_BACKEND_CONNECTOR_PROXY_TIMEOUT_SECONDS`.
