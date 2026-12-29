// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import { processInstanceLifecycleVisibility } from './lifecycleActions';

describe('processInstanceLifecycleVisibility', () => {
  it('hides every action on finished statuses', () => {
    for (const status of ['complete', 'terminated', 'cancelled']) {
      expect(processInstanceLifecycleVisibility(status)).toEqual({
        terminate: false,
        cancel: false,
        suspend: false,
        resume: false,
      });
    }
  });

  it('shows terminate, cancel and suspend on live statuses', () => {
    for (const status of ['running', 'waiting', 'user_input_required', 'not_started']) {
      expect(processInstanceLifecycleVisibility(status)).toEqual({
        terminate: true,
        cancel: true,
        suspend: true,
        resume: false,
      });
    }
  });

  it('swaps resume in for suspend and hides cancel when suspended', () => {
    expect(processInstanceLifecycleVisibility('suspended')).toEqual({
      terminate: true,
      cancel: false,
      suspend: false,
      resume: true,
    });
  });

  it('keeps only terminate while cancelling or in error', () => {
    for (const status of ['cancelling', 'error']) {
      expect(processInstanceLifecycleVisibility(status)).toEqual({
        terminate: true,
        cancel: false,
        suspend: false,
        resume: false,
      });
    }
  });
});
