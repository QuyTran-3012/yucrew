// library-expected: cases/02.test.mjs::reset-keeps-contract
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

test('cases/02.test.mjs::reset-keeps-contract', () => {
  const run = spawnSync(process.execPath, ['node_modules/jest/bin/jest.js'], {
    encoding: 'utf8',
    env: { ...process.env, NODE_OPTIONS: '--experimental-vm-modules' },
  });
  assert.equal(run.status, 0, 'every test must start with a complete mock');
});
