// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import taskReview from './en-US/taskReview.json';

type Review = typeof taskReview;
type AssignmentEvents = 'taskClaimed' | 'taskUnclaimed' | 'taskReassigned' | 'taskTakenOver';

export function withTaskAssignmentMessages(locale: Omit<Review, 'assignment' | 'detail'> & {
  assignment?: Review['assignment'];
  detail: Omit<Review['detail'], 'events'> & {
    events: Omit<Review['detail']['events'], AssignmentEvents> & Partial<Pick<Review['detail']['events'], AssignmentEvents>>;
  };
}): Review {
  return {
    ...locale,
    assignment: locale.assignment ?? taskReview.assignment,
    detail: { ...locale.detail, events: { ...taskReview.detail.events, ...locale.detail.events } },
  };
}
