// library-expected: cases/01.test.mjs::status-outcomes
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

test('cases/01.test.mjs::status-outcomes', () => {
  for (const [broken, expected] of [['0', 0], ['1', 1]]) {
    const run = spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test'], {
      encoding: 'utf8',
      env: { ...process.env, BROKEN_PAGE: broken },
    });
    assert.equal(run.status, expected, `page variant ${broken}`);
  }
});
