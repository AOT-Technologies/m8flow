// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import { formatRelativeTime } from './relativeTime';

describe('formatRelativeTime', () => {
  const nowMs = 1_700_000_000_000;

  it('returns an em dash for null/undefined', () => {
    expect(formatRelativeTime(null, nowMs)).toBe('—');
    expect(formatRelativeTime(undefined, nowMs)).toBe('—');
  });

  it('formats hours and days like the mockup', () => {
    const nowSec = Math.floor(nowMs / 1000);
    expect(formatRelativeTime(nowSec - 2 * 3600, nowMs)).toBe('2h ago');
    expect(formatRelativeTime(nowSec - 3 * 86400, nowMs)).toBe('3d ago');
  });
});

describe('formatRelativeTimeVerbose', () => {
  const nowMs = 1_700_000_000_000;

  it('matches My tasks mockup phrasing', async () => {
    const { formatRelativeTimeVerbose } = await import('./relativeTime');
    const nowSec = Math.floor(nowMs / 1000);
    expect(formatRelativeTimeVerbose(nowSec - 10 * 3600, nowMs)).toBe('about 10 hours ago');
    expect(formatRelativeTimeVerbose(nowSec - 3 * 86400, nowMs)).toBe('3 days ago');
  });
});

describe('formatDateTime', () => {
  it('uses the app language, not the browser locale', async () => {
    const { default: i18n } = await import('@/i18n');
    const { formatDateTime } = await import('./relativeTime');
    const iso = '2026-12-23T10:05:00Z';
    const expected = new Date(iso).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' });
    expect(formatDateTime(iso)).toBe(expected);
    expect(formatDateTime(null)).toBe('—');
    expect(formatDateTime('not a date')).toBe('—');
  });
});
