# Eligibility Check Child

This reusable child process declares an `applicantName` process input and a `decision` process output. The **Evaluate applicant** script task also displays task-level I/O declarations with those names; the script uses the process-level values directly. It verifies that the mapped input is present, sets the `decision` output to `approved`, and creates a child-only `childAuditCode` value to demonstrate that unmapped child data should not leak into the parent.

Import this template, create a process model, and publish it before configuring the **Call Activity Data Mapping** parent template. In the parent's Called Element settings, use **Search** to select this published child model.

The process inputs and outputs used by the Call Activity are in the BPMN process's `ioSpecification`. The matching names in the script task's **Input/Output Management** section are provided as visible declarations. Keep the process-level IDs and names as `applicantName` and `decision`. Publish the child after changes, then reselect it in the parent so the mapping choices refresh.
