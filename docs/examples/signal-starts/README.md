<!--
SPDX-FileCopyrightText: 2026 AOT Technologies
SPDX-License-Identifier: Apache-2.0
-->

# Verify Signal Start Events

Run M8Flow with a core build containing the Signal Start changes. Apply the M8Flow migrations and start the scheduler worker and beat before running the sample.

1. Extract the outer ZIP. Import each of the five inner ZIPs under **Templates** and publish the templates.
2. Create one process model per template. Also create two more models from the single receiver template.
3. Publish the two senders, two copies of the single receiver, the Multiple receiver, and the Parallel Multiple receiver. Leave the third single receiver in draft.
4. Check that only the two senders offer **Start process** among these models.
5. Start each sender in the order below. After each run, wait for the next scheduler poll, then refresh **Process Instances**. Both senders should complete. Check these cumulative receiver counts.

| Sender run | Each published single receiver | Multiple receiver | Parallel Multiple receiver | Draft receiver |
| --- | ---: | ---: | ---: | ---: |
| A | 1 | 1 | 0 | 0 |
| A again | 2 | 2 | 0 | 0 |
| B | 2 | 3 | 1 | 0 |
| B again | 2 | 4 | 1 | 0 |
| A | 3 | 5 | 2 | 0 |

Sender A uses an Intermediate Signal Throw. Sender B uses a Signal End Event. The single receiver listens for A. The Multiple receiver listens for A or B. The Parallel Multiple receiver waits for A and B.

To test pausing, publish one signal for the Parallel Multiple receiver, pause it, and then resume it. Throw the other signal to complete the captured cycle. A newly published replacement release starts a fresh cycle.
