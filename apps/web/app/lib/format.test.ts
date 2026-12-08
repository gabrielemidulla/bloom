import assert from 'node:assert/strict';
import {test} from 'node:test';

import {formatCount, formatDate} from './format.ts';

void test('a date is the day the server gave, wherever the browser is', () => {
  // `process.env.TZ` is read when a date is formatted, so this moves the
  // browser west of Greenwich, where local midnight UTC is the day before.
  const zone = process.env.TZ;
  try {
    for (const where of ['America/Los_Angeles', 'Pacific/Kiritimati']) {
      process.env.TZ = where;
      assert.equal(formatDate('2025-06-18T00:00:00Z'), 'Jun 18, 2025');
      assert.equal(formatDate('2025-06-18T23:59:59Z'), 'Jun 18, 2025');
    }
  } finally {
    process.env.TZ = zone;
  }
});

void test('a count reads at a glance, and in full for a screen reader', () => {
  assert.equal(formatCount(215_870), '216K');
  assert.equal(formatCount(12_480), '12.5K');
  assert.equal(formatCount(999), '999');
  assert.equal(formatCount(215_870, true), '215,870');
});
