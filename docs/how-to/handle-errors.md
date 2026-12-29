# Handle errors in a process

Decide what a process does when a script or service task fails: catch the error
and continue on another path, or let the process instance stop in the error
state.

## Prerequisites

- A role that can edit process models: `editor` or `tenant-admin`.
- A process model with a script task or a service task.

## Know what can be caught

Only errors with a code can be caught:

| Source | Error code |
|---|---|
| A script runs `raise BpmnError("OUT_OF_STOCK", "No stock left")` | The code you choose |
| The remote service answers with an HTTP error | `HttpError` and the status, such as `HttpError404` |
| The connector proxy doesn't answer in time | `ConnectorTimeout` |
| Another connector failure | The code the connector returns, such as `HTTP_CONNECT_ERROR` |
| The process reaches an error end event | The code of the error you select on it |

These failures have no code, so nothing catches them and the instance goes into
the error state: a bug in a script, a parameter expression that can't be
evaluated, a missing secret or connector profile, a connector that doesn't
exist, and a connector proxy that isn't running. Fix the cause instead.

A process that uses compensation can't contain error events yet.

## Catch an error on a task

1. In the process modeler, append a boundary event to the task and change it to
   an **Error boundary event**.
2. In the properties panel, open **Error**. Under **Global error reference**,
   select an error or **Create new ...**.
3. Enter a **Name** and the **Code** to catch, for example `HttpError404`. Leave
   the code empty to catch every error that has a code.
4. Optional: Enter a **Variable Name**, for example `failure`.
5. Connect the boundary event to the tasks that handle the error.

The handler's tasks can then read the variable:

```python
reason = f'{failure["code"]}: {failure["message"]}'
```

The name, code and variable belong to the error, so every event that uses the
same error shares them.

## Catch errors from a whole process or sub-process

Use an error event sub-process instead of a boundary event on every task:

1. Add a sub-process next to the tasks it protects, inside the same process or
   sub-process.
2. In its change-element menu, select **Event sub-process**.
3. Change its start event to an **Error start event**, then set the error as
   described above.
4. Model the handling steps inside it.

When it catches an error, it cancels everything still running around it,
including waiting user tasks, and its own steps run instead.

## Choose a pattern

| # | You want to | Model |
|---|---|---|
| 1 | React to a business error in a script | `raise BpmnError("CODE", "message")`, and an error boundary event with that code on the script task |
| 2 | React to an API error | Error boundary event with a code such as `HttpError404` on the service task |
| 3 | React to a slow or hanging service | Error boundary event with the code `ConnectorTimeout` on the service task |
| 4 | Handle errors from several steps in one place | Put the steps in a sub-process, and an error boundary event on the sub-process |
| 5 | Handle an error from a called process | Error boundary event on the call activity |
| 6 | Report a failure from a sub-process to its parent | Error end event in the sub-process, and an error boundary event with the same code on it |
| 7 | Handle any error in the process the same way | Error event sub-process with an empty code |
| 8 | Stop the instance | Nothing. An error that nothing catches puts the instance into the error state |

The nearest matching catcher handles the error. m8flow looks at the task's own
boundary events first, then at the event sub-processes beside it, then at the
boundary events of the sub-process or call activity around it, and so on
outward. For the exact rules, see
[BPMN support](../reference/bpmn-support.md#error-and-escalation-events).

If two boundary events on the same task match, the one that comes first in the
BPMN file wins. The diagram doesn't show that order, so don't combine a boundary
event that has a code with one that has none on the same task.

To see each pattern run, start the
[error handling samples](../examples/error-handling/README.md).

## See what failed

Open the process instance and click the failed task, or the event that caught
the error, on the diagram. The dialog shows the error code, message, failed task
and time.

If you're allowed to see task data, it also shows what the remote service
answered, cut to 4,000 characters. m8flow removes secret values it knows, but
the answer can contain other private data.

## Related pages

- [Call an external service from a process](call-external-services.md)
- [BPMN support](../reference/bpmn-support.md)
- [Troubleshoot m8flow](troubleshoot.md)
