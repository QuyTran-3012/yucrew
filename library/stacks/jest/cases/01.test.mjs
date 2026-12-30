// library-expected: cases/01.test.mjs::rejects-unavailable
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

test('cases/01.test.mjs::rejects-unavailable', () => {
  for (const [ignoresOutage, expected] of [['0', 0], ['1', 1]]) {
    const run = spawnSync(process.execPath, ['node_modules/jest/bin/jest.js'], {
      encoding: 'utf8',
      env: {
        ...process.env,
        NODE_OPTIONS: '--experimental-vm-modules',
        IGNORES_OUTAGE: ignoresOutage,
      },
    });
    assert.equal(run.status, expected, `ignores outage: ${ignoresOutage}`);
  }
});
