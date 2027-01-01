// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

const TERMINAL = new Set(['complete', 'terminated', 'cancelled']);
const SUSPENDABLE = new Set(['running', 'waiting', 'user_input_required', 'not_started']);

export type ProcessInstanceLifecycleVisibility = {
  terminate: boolean;
  cancel: boolean;
  suspend: boolean;
  resume: boolean;
};

/** Header buttons from [Terminate, suspend, and resume on process instance detail].
 * Hide all of them once the instance is finished. One in `error` isn't: it can
 * still be terminated, which frees its business key. Resume swaps into the suspend slot.
 * Cancel needs a running instance: resume a suspended one first, and a
 * `cancelling` one is already undoing its work (terminate stays available). */
export function processInstanceLifecycleVisibility(
  status: string,
): ProcessInstanceLifecycleVisibility {
  if (TERMINAL.has(status)) {
    return { terminate: false, cancel: false, suspend: false, resume: false };
  }
  return {
    terminate: true,
    cancel: SUSPENDABLE.has(status),
    suspend: SUSPENDABLE.has(status),
    resume: status === 'suspended',
  };
}
