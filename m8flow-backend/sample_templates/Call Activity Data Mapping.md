# Call Activity Data Mapping

## Use case

This example models customer intake and a reusable eligibility check. The parent maps `customerName` to the child input `applicantName`, then maps the child output `decision` to the parent's `eligibilityResult`. The parent keeps `privateMemo` private, and the child's `childAuditCode` must not be copied back.

Both related processes are included in one BPMN collaboration. The Call Activity points directly to the child process in this file, so you do not need to search for or configure a separate child model. Template import assigns unique process IDs and updates the Call Activity and diagram references together.

## Try it

1. Import this ZIP from **Templates** and create a process model.
2. Open the model in the Process Modeler. Select **Check customer eligibility** and click **Launch Editor** to open the child process diagram in the same BPMN file.
3. Publish the model, start it, and choose **Customer intake** as the participant. The child eligibility process is invoked by the Call Activity; do not start that participant directly.
4. The parent process completes automatically if the mapped input and output work. A failed assertion means a mapping failed or unmapped data was exposed/changed.
5. Open **View XML** to inspect `ioSpecification`, `dataInputAssociation`, and `dataOutputAssociation`.

The modeler currently has no dedicated controls for authoring Call Activity input/output mappings. The XML editor preserves these standard BPMN elements through import, save, and reload; use **View XML** or an external BPMN editor to create or change the mappings.

This example uses simple one-source/one-target associations. It does not use Camunda-specific mapping extensions.
