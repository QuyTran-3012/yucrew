// library-expected: templates/page-object.test.mjs::page-object
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';

function run(variant) {
  return spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test'], {
    encoding: 'utf8', env: { ...process.env, PAGE_VARIANT: variant },
  }).status;
}

test('templates/page-object.test.mjs::page-object', () => {
  assert.equal(run('good'), 0, 'accepts the working page');
  assert.equal(run('unnamed'), 1, 'rejects a button without its name');
  assert.equal(run('unchanged'), 1, 'rejects a missing saved state');
});
