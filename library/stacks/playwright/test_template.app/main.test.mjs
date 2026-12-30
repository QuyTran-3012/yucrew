import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const spec = 'test_template.spec.ts';
const runSpec = () =>
  spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test']).status;

test('the template runs and can fail', () => {
  const original = readFileSync(spec, 'utf8');
  assert.equal(runSpec(), 0);
  for (const [right, wrong] of [
    ["result.ok ? 'Saved' : 'Refused'", "'Saved'"],
    ["requests.push(name)", "requests.push('x')"],
  ]) {
    assert.ok(original.includes(right), right);
    writeFileSync(spec, original.replace(right, wrong));
    assert.equal(runSpec(), 1, wrong);
  }
});
