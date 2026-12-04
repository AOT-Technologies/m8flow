# Call Activity Data Mapping

## Use case

This example models customer intake and a reusable eligibility check. The parent maps `customerName` to the child input `applicantName`, then maps the child output `decision` to the parent's `eligibilityResult`. The parent keeps `privateMemo` private, and the child's `childAuditCode` must not be copied back.

The child is a separate process model. Import and publish **Eligibility Check Child** first. Then import **Call Activity Data Mapping**, create a process model, and use **Search** in the Call Activity's Called Element settings to select the published child. The mapping controls load the child's declared inputs and outputs.

## Try it

1. Import `Eligibility Check Child.zip` from **Templates**, create a process model, and publish it.
2. Import this ZIP and create a second process model.
3. Open the parent in the Process Modeler. Select **Check customer eligibility**, use **Search** under Called Element, and select the published **Eligibility Check Child** model.
4. Confirm that the input mapping `customerName` maps to `applicantName` and the output mapping `decision` maps to `eligibilityResult`. Adjust them if needed.
5. Publish and start the parent process directly. It has one executable process, so the start action does not ask for a collaboration participant or correlation key.
6. The parent process completes automatically if the mapped input/output work. A failed assertion means a mapping failed or unmapped data was exposed/changed.
7. Open **View XML** to inspect `ioSpecification`, `dataInputAssociation`, and `dataOutputAssociation`.

This example uses simple one-source/one-target associations. It does not use Camunda-specific mapping extensions.
