# BPMN support

This page lists the BPMN 2.0 elements you can use in an m8flow process model,
and the ones the catalog rejects when you save a BPMN file.

## Rejected constructs

The catalog checks every BPMN file you save, create, copy, or import. If the
file contains one of the following constructs, the save fails with the
`unsupported_bpmn` error:

| Construct | BPMN element |
|---|---|
| Unsupported Message Event forms | Message events outside the supported collaboration routes and externally correlated catches described below |
| Conversations | `conversation`, `subConversation`, `callConversation`, `globalConversation`, `conversationLink`, `conversationAssociation`. These are modeling-only and nothing runs them. Put correlation keys directly on the `collaboration`. |
| Choreographies | `choreography`, `choreographyTask`, `subChoreography`, `callChoreography`, `globalChoreographyTask`, `choreographyRef`. These are modeling-only; model each participant's process instead. |
| Unsupported compensation start-event forms | Compensation starts outside an inline event subprocess belonging to a regular embedded subprocess (including top-level placement), additional start events or event definitions, multiple compensation handlers per subprocess (including a boundary handler alongside an inline handler), recursive compensation or Cancel Events inside the handler, and sequence flows entering or leaving the handler. |
| Unsupported event subprocesses | `subProcess` with `triggeredByEvent="true"` must have at least one start event. Each start event must have a supported definition: error, escalation, signal, non-interrupting timer, message satisfying the correlation and routing requirements below, or an inline compensation handler as described below. |

An ordinary embedded `subProcess` is allowed. So are event subprocesses that
start from an error, escalation or signal event, and non-interrupting timer event
subprocesses: the timer fires inside the running instance and the main path
keeps going. Signal event subprocess handlers can contain human tasks, which
become work items in the assigned user's inbox. Human tasks inside timer event
subprocesses don't become work items yet.

## Supported elements

The engine runs the following elements:

| Category | Elements |
|---|---|
| Events | Start event, end event, intermediate catch and throw events, boundary events |
| Event definitions | Timer, signal, escalation, error, link |
| Tasks | Task, user task, manual task, script task, service task, business rule task, sequential and parallel multi-instance activities |
| Gateways | Exclusive, parallel, inclusive, complex, exclusive event-based |
| Structure | Embedded subprocess, call activity, pools, lanes, sequence flows with conditions |
| Data | Data objects, data stores |

### Complex gateways

A complex gateway joins parallel branches and continues once its activation
condition is true, for example after two of three reviews. In the designer,
change a gateway to **Complex gateway** and enter the **Activation condition** in
the properties panel.

- The condition is a Python expression over the data of the branches that have
  arrived. `activationCount` is the number of those branches, so
  `activationCount >= 2` continues after any two. If the condition reads a value
  that a branch submits, set it first, for example to `None`, in a script before
  the split.
- The process continues once. The other branches stay open, and so do their user
  tasks. The instance completes only after they are done, and their answers are
  kept.
- If every branch has arrived and the condition is still false, the instance goes
  into the error state.
- You can save a draft without a condition, but publishing it fails when the
  gateway joins several branches.

### Timer start cycles

Timer start events accept standard BPMN ISO 8601 cycle values and supported
Camunda-style cron cycles. For example, `R/PT5M` is a repeating ISO 8601 cycle
with a five-minute interval. Cron values use six required fields—seconds,
minutes, hours, day of month, month, and day of week—with an optional seventh
year field. For example, `0 0/5 * * * ?` runs every five minutes. Exactly one
of day of month or day of week must be `?`; numeric weekdays use `1` for Sunday
through `7` for Saturday. The optional year field supports years 1970 through
2199. Cron schedules are calculated in UTC. Core supports a Camunda-style
subset, so unsupported expressions are rejected when the model is published
with a validation error.

### Signal publication and broadcast

Signal throws publish one occurrence to every eligible waiting signal catch,
boundary, event-subprocess start and top-level Signal Start in the same tenant.
Matching uses the resolved signal name, including case, rather than the XML ID.
The throwing instance does not need a local catcher. Intermediate and end
throws are supported, including catches after an event-based gateway.

Local catchers react during the throwing transition. Other instances and
top-level Signal Starts receive deliveries through Celery scheduler polls. Run the
worker and beat scheduler (`m8flow_backend.scheduler.poll_due_task`). The
default poll interval is 10 seconds (`M8FLOW_SCHEDULER_POLL_SECONDS`). NATS is
not required: core persists publications, subscription snapshots and delivery
receipts in the application database. A failed attempt remains retryable, and
committed delivery does not consume the same occurrence twice. Later catchers
do not receive old occurrences. The host has no external signal publication endpoint.

The scheduler rotates which active tenant goes first in each poll, so a tenant
with a sustained backlog cannot indefinitely delay another tenant. Within a
tenant's batch, the scheduler reserves capacity for signal deliveries even when
the timer or message queue is full. Unused capacity is available to the other
queue. A custom positive batch limit of one permits one item from each queue,
up to two total across tenants. Larger limits keep their total batch cap.

Publishing or resuming a model enables its current release's Signal Starts.
Pausing, unpublishing or deleting the model stops later signals from matching its
Signal Starts. The scheduler still attempts deliveries queued before that change
and starts instances from the release captured when the signal was thrown.
Existing running instances keep their own subscriptions. Signals never cross tenants.

### Event races after event-based gateways

Each event-based gateway supports at most one timer catch branch; saving a model
with multiple timer branches on the same gateway is rejected with
`unsupported_bpmn` (HTTP 400). Versioned drafts are revalidated on publication.
Separate gateways may each have their own timer.

An exclusive event-based gateway can wait for a signal and a timer, or a signal
and a modeled cross-pool message. The first event consumed by the runtime wins.
The losing branch cannot execute: signal listeners are retired and gateway timer
jobs are removed. A queued signal is consumed when delivered, rather than when
published.

In a model with one executable process, an exclusive event-based gateway can also
wait for an external message, next to a timer, a signal, or another message.
Model the message branch as an intermediate message catch event with a
correlation key, and send the message with
[`POST /v1.0/m8flow/messages/correlate`](http-api.md#external-bpmn-message-delivery).
A message that arrives after another event has won returns HTTP 404. If two
branches wait for the same message name and key, delivery returns HTTP 409. These
models are still rejected on save with `unsupported_bpmn`:

- a Receive Task directly after the gateway
- a message catch after the gateway in a model with several executable pools,
  unless a message flow from another pool targets it

Instantiating event-based gateways (`instantiate="true"`, the gateway starts the
process) and parallel ones (`eventGatewayType="Parallel"`, all events are needed)
are not supported. Saving, importing or publishing one is rejected with
`unsupported_bpmn` and a message naming the gateway and its type.

If timer processing is delayed, a signal published after the timer deadline can
still win when delivered before the runtime consumes the timer. An overdue
deadline alone does not select the timer branch. If the timer is consumed first,
later signal delivery cannot change the winner. Scheduler and signal delivery
processing order therefore determines which outcome appears in the task inbox.

M8Flow uses `m8flow-core==1.1.0b19`, which includes the
[event-based gateway fixes](https://github.com/AOT-Technologies/m8flow-core/pull/70).

Download the [importable signal/timer template ZIP](../examples/signal-timer-event-gateway-template.zip)
to test both winner orders. It contains the BPMN diagram, task forms and a README
with import and test instructions. Start one instance at a time; complete Publish
signal within 60 seconds for the signal outcome, or let the timer fire first and
then publish the signal late to verify that only the timer outcome remains.

### Signal event subprocesses

A signal start must reference a BPMN signal through `signalRef`, or have a
nonblank start-event `name` when no reference is present. Core uses that name
to match thrown signals. Starts with neither are rejected when saving a model.

A signal start inside an event subprocess interrupts its enclosing scope by
default (`isInterrupting="true"`). Active work in that scope is cancelled and
the handler runs in its place; work outside that scope continues. With
`isInterrupting="false"`, the handler runs alongside the main path. Each new
signal can start another handler while the enclosing scope remains active,
including while previous handlers are still running. Handler human tasks can
be claimed and completed normally.

### Top-level Signal Starts

An Intermediate Signal Throw or Signal End Event broadcasts within the tenant.
Each matching Start Event in a published process creates a new instance.
Multiple Starts with signal triggers create an instance for each occurrence of
any listed signal. Parallel Multiple Starts require each listed signal, in any
order, before an instance is created. Repeating the same signal before the other
signals arrive still counts once. After an instance starts, a new cycle requires
all listed signals again.

The Designer offers **Start process** for a model with a None Start, including
models with both None and Signal Starts. Draft and paused models receive no
new Signal Starts. Pausing, unpublishing, or replacing a release disables future
matching for that release. Captured signal deliveries remain eligible, including
Parallel Multiple Start progress for the same release. A replacement release
begins its own cycle.

See [Verify Signal Start Events](../examples/signal-starts/README.md) for importable examples and expected results.

### Intermediate Message Catch Events

Use a named BPMN message and a complete correlation key with retrieval paths
for the incoming JSON and bindings for the waiting workflow. The same key can
contain several properties. Each accepted delivery advances one matching wait.
See [the HTTP correlation endpoint](http-api.md#external-bpmn-message-delivery).

### Collaboration correlation

With `m8flow-core==1.1.0b9`, collaboration models accept `correlationKey`,
`correlationProperty`, `correlationSubscription`, and `correlationPropertyBinding`.
Declare properties at definitions level, keys in the collaboration, and complete
bindings on the receiving process. Each receiver requires one complete applicable
key; separate retrieval declarations can address different messages.

The shared collaboration key bounds the group. Internal delivery also matches
the tenant, deployment, BPMN version and modeled destination before comparing
the receiver's bound property values. Zero or multiple recipients leave the
message pending. Internal delivery can create a participant at a process-level
message start event, inheriting the sender's group and modeled payload through
`messageVariable`. Internal and external delivery both support active waits at
top-level intermediate message catches, message boundary events, and message
starts in top-level event subprocesses. External callers must select a
collaboration group or an existing process instance, as described in the
[HTTP correlation endpoint](http-api.md#external-bpmn-message-delivery).

Relative slash-separated paths remain supported. Mark `messagePath` or
`dataPath` with `language="python"`, or inherit `expressionLanguage="python"`
from definitions, to use expressions such as `order['id']`. Retrieval expressions
see incoming JSON fields; bindings see the receiving task/scope data. Missing or
non-scalar results cannot match. Values match exactly, including type and case.
Each retrieval still contains one `messagePath`; arbitrary XPath is unsupported.

Internal throws evaluate their modeled payload once, defaulting to `{}`. Core
persists the payload and evaluated correlation digest across scheduler retries.
Designer preserves these constructs through XML import and export; no additional
visual authoring controls are introduced.

Correlation data uses the existing workflow and message subscription schema.

### Conditional start events

A conditional start event placed directly on a process starts an instance when
its condition becomes true. The condition reads **facts**: named values stored
per process model, written over HTTP, by a script with `set_fact`, or by a
scheduled connector read. See
[process model facts](http-api.md#process-model-facts).

```xml
<bpmn:startEvent id="StockLow">
  <bpmn:extensionElements>
    <m8flow:conditionalStart key="sku" singleActive="true" holdFor="PT10M" />
  </bpmn:extensionElements>
  <bpmn:conditionalEventDefinition>
    <bpmn:condition xsi:type="bpmn:tFormalExpression">stock_level &lt; 50</bpmn:condition>
  </bpmn:conditionalEventDefinition>
</bpmn:startEvent>
```

The `m8flow` prefix is `https://m8flow.io/schema/bpmn/1.0`. All options are
optional:

- `key` names the item the facts describe, such as a product code. Facts and
  start decisions are tracked per key, and the instance receives the key as a
  variable of that name.
- `singleActive="true"` skips a start while the previous instance for the key
  is still open.
- `holdFor` is an ISO 8601 duration. The condition must still be true after it.

An instance starts once each time the condition turns from false to true for a
key, with the facts it saw as variables. It starts again only after the
condition has been false. Each start event is tracked on its own, so separate
thresholds use separate start events. Only the published version watches
facts, with the conditional starts of every BPMN file in it, as timer starts
do. A draft with an invalid condition or option still saves; publishing it
fails with the reason.
When you publish, every key whose condition is already true starts one
instance; a new version remembers the previous one's results. A process whose
only start events are conditional refuses a manual start with 422
`start_condition_not_met`, unless the `variables` supplied with it meet the
condition.

A process with a conditional start can't contain a
[call activity](#call-activities) yet. Publishing or resuming it fails with
`unsupported_bpmn`.

A paused model starts nothing, but it still stores new facts and its fact
sources keep polling, so resuming uses current values. Deleting a model removes
its fact sources, facts and start results. A new model at the same path starts
without them.

In a script, `set_fact("inventory/reorder", "stock_level", 40, key="A1")`
writes a fact of any model in the same tenant. A chain of ten starts that feed
each other is stopped as a loop.

Put every user task of a conditionally started process in a lane. The
instance is started by the system, not by a person, so a task with no lane
goes to the system and nobody can complete it. Timer and signal starts work
the same way.

### Call activities

A call activity's `calledElement` names the BPMN process ID of a published
process model in the same tenant. The child runs inside the parent instance,
and the parent continues when the child completes.

Standard BPMN input and output mappings can be defined with the call activity's
`ioSpecification`, `dataInputAssociation`, and `dataOutputAssociation` elements.
For an input mapping, the association's `sourceRef` identifies a supported
parent data item and its `targetRef` identifies a call-activity `dataInput`. The
call-activity data item's `name` must match a `dataInput` name in the called
process; the value is then available to that child input. Output mappings work
in the opposite direction: the call-activity `dataOutput` name must match a
called-process `dataOutput` name, and the association's `targetRef` identifies
the parent data item to update. Parent references can identify process
properties, data-object references, or process I/O items.

When associations are present for a direction, only those mapped values cross
that direction of the call boundary. This allows a parent value to be renamed
for the child and keeps other parent values private. If a direction has no
associations, M8Flow preserves its existing pass-through behavior for that
direction. This also applies when mappings exist in the other direction, for
backward compatibility with existing models. Models with no mappings therefore
continue to pass data in and out as before.

The current runtime supports simple associations with exactly one `sourceRef`
and one `targetRef`. Association `assignment` and `transformation` elements,
multiple sources, data-store references, and selecting among alternative input
or output sets are not supported; the model is rejected with a validation
error when it is started. Each mapped call input or output must match exactly
one item by name in the called process. Camunda-specific `camunda:in` / `camunda:out`,
`calledElementBinding`, and `versionTag` extensions are separate compatibility
work and are not covered by these standard BPMN mappings.

The Process Modeler provides **Input mappings** and **Output mappings** groups
in the Call Activity properties panel. Use them to select a supported parent
data item and a declared child input or output name. The editor validates that
parent references belong to the containing process, child names are declared
unambiguously, and the child process I/O sets are supported; incomplete or
invalid mappings cannot be saved. The browser regression test authors mappings
through these controls, saves and reloads the BPMN, then executes the sample to
verify the mapped data transfer.
The [Call Activity Data Mapping sample template](../../m8flow-backend/sample_templates/README.md#template-10)
demonstrates a renamed input, a mapped output, and data that remains private to
each process.

### Transaction cancellation and compensation

With `m8flow-core` 1.1.0b9, a regular embedded subprocess can contain an inline
undo handler defined as a `subProcess` with `triggeredByEvent="true"` and one
compensation start event. The handler runs only when compensation selects its
completed containing subprocess. It reads that occurrence's completion snapshot,
and values written by the handler remain local to its saved data. Active or
cancelled parents cannot be compensated. Inline handlers stay
outside normal sequence flow and replace default child compensation.

The catalog delegates this validation to the public core API for both ordinary
saves and creation from templates. Root-process inline handlers and recursive
compensation inside inline handlers return `unsupported_bpmn`.

Add a Cancel End Event directly inside a Transaction and attach one
interrupting Cancel Boundary Event to the Transaction. Use a compensation
boundary event and an association to connect each completed activity to an
undo handler. The handler runs outside normal sequence flow.

Cancellation closes the Transaction's active tasks and timers. It runs undo
handlers in reverse completion order and then follows the Cancel Boundary
path. Normal completion follows the Transaction's ordinary outgoing flow.

If an undo handler fails, an operator with permission to manage the instance
can select **Retry compensation** on the instance detail page after resolving
the cause. The retry resumes the failed handler and keeps completed undo steps.

This action requires a core version that supports `compensation_only` on
`RetryProcessInstanceCommand`. In this mode, the command checks for a failed
compensation handler when it executes and rejects an ineligible retry before
running any ordinary service-task recovery.

### Multi-instance activities

A multi-instance activity runs once per item of the collection variable named in
`loopDataInputRef`, or `loopCardinality` times. It runs its iterations one after
another (`isSequential="true"`) or side by side. A collection reference names a
process variable; inline collection expressions are not supported. Cardinality
expressions are evaluated when the activity starts. A cardinality of zero, or an
empty collection, completes the activity at once with an empty output
collection; negative literal cardinalities are rejected.

Each iteration has its own data:

| Name | Value |
|---|---|
| `inputDataItem` | The iteration's item. In a cardinality loop, its zero-based index. |
| `outputDataItem` | The iteration's result. |
| `loopCounter` | The iteration's zero-based position, as in Camunda 7. |
| `nrOfInstances` | How many iterations the activity runs. |
| `nrOfActiveInstances` | How many iterations haven't finished. In a sequential loop, 1 until the last one finishes. |
| `nrOfCompletedInstances` | How many iterations have finished. |

These names stay in their iteration: they never become process variables, and
one iteration can't overwrite another's. A user task's form opens with its own
iteration's values, and what the user submits stays in that iteration.

To collect results, define both `loopDataOutputRef` and `outputDataItem`. The
output collection lists each finished iteration's `outputDataItem` in input
order, whatever order the iterations finish in. When the activity runs again,
for example in a rework loop, it starts a new output collection. Without an
output mapping, the other variables an iteration sets flow back to the process,
and the last iteration to finish wins.

A `completionCondition` is evaluated after each iteration finishes, with that
iteration's data, so it can use the output item and the counters, for example
`nrOfCompletedInstances >= 2`. When it's true, the activity completes: a
sequential loop starts no more iterations, and a parallel loop cancels the ones
still running, including their user tasks. Iterations that didn't finish aren't
in the output collection.

The loop counters and completion conditions on parallel loops need an
m8flow-core release that includes multi-instance runtime support. On an older core, such as `1.0.0b3`,
saving a model with a completion condition on a parallel loop fails with
`unsupported_bpmn`, and a sequential condition that uses a counter fails when
it's evaluated.

## Error and escalation events

An error or escalation moves outward from the activity that throws it until a
matching catcher handles it: first the boundary events on that activity, then
the event subprocesses beside it, then the same around the enclosing
subprocess, multi-instance activity or call activity. A catcher matches the
error or escalation code, and a catcher with no code catches any event of its
type. An error catcher never catches an escalation, and an escalation catcher
never catches an error. A handler that throws again passes the event outward,
never to itself.

Errors come from error end events, from scripts that run
`raise BpmnError("CODE", "message")`, and from connector failures that have a
code, such as `HttpError404`, or `ConnectorTimeout` when the connector proxy
doesn't answer in time.

| Situation | What happens |
|---|---|
| An escalation nothing catches | It's ignored and the flow continues. |
| An error nothing catches | The process instance goes into the error state. |
| Caught by an interrupting catcher (an error catcher, or an escalation catcher without `isInterrupting="false"` / `cancelActivity="false"`) | The rest of the caught scope is cancelled, including waiting user tasks, and the handler runs in its place. |
| Caught by a non-interrupting escalation catcher | The handler runs beside the main path, which keeps going. |

When the error has a variable name, that variable receives the error's `code`
and `message`.

Other Python exceptions, and connector failures without a code such as a
missing secret or profile, are never caught. They put the process instance into
the error state. For examples, see
[Handle errors in a process](../how-to/handle-errors.md).

## Tasks in m8flow

A plain **task** (`bpmn:task`) waits for a person to submit it, even without
a form. The task goes to the lane's group, or to the
process initiator when there's no lane.

Several task types take m8flow-specific settings in the properties panel:

- **User task.** Binds to a form schema file (JSON Schema) and an optional UI
  schema file in the same process model. The lane decides who can complete the
  task.
- **Script task.** Runs a Python script against the instance data. You can
  store unit tests for it on the task and run them from the process-model
  overview.
- **Service task.** Calls a connector operator, such as `http/PostRequestV2`.
  Parameters can contain `M8FLOW_SECRET:<key>` sentinels, and the optional
  `m8flow_profile` parameter selects a connector profile.
- **Business rule task.** Evaluates a DMN decision table stored in the same
  process model. A model can have several DMN files, and a DMN file several
  decisions; each decision id must be defined in only one file.

## Files in a process model

A process model folder can hold the following files:

| Extension | Opens in | Purpose |
|---|---|---|
| `.bpmn` | Process modeler | Process diagrams. One file is the primary diagram that starts. |
| `.dmn` | DMN editor | Decision tables |
| `.json` | Form editor or code editor | Form schema, UI schema, example data, and BPMN unit tests (`test_*.json`) |
| `.md` | Markdown editor | Instructions and notes |

You can also upload `.txt`, `.xml`, `.svg`, `.html`, and `.css` files. The
names `process_model.json` and `process_group.json` are reserved for m8flow
metadata.

## Related pages

- [About process execution](../explanation/process-execution.md)
- [Call an external service from a process](../how-to/call-external-services.md)
