// library-expected: cases/03.test.mjs::timer-completes
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

test('cases/03.test.mjs::timer-completes', () => {
  const run = spawnSync(process.execPath, ['node_modules/jest/bin/jest.js'], {
    encoding: 'utf8',
    env: { ...process.env, NODE_OPTIONS: '--experimental-vm-modules' },
  });
  assert.equal(run.status, 0, 'the timer spec must complete');
});
