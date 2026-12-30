import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const spec = 'test_template.spec.ts';
const runSpec = () => spawnSync(process.execPath, ['node_modules/jest/bin/jest.js']).status;

test('the template runs and can fail', () => {
  const original = readFileSync(spec, 'utf8');
  assert.equal(runSpec(), 0);
  for (const [right, wrong] of [
    ['async (items: string[]) => items.length', 'async (items: string[]) => items.length + 1'],
    ["throw new Error('unavailable')", "throw new Error('other')"],
    ['jest.advanceTimersByTime(100)', 'jest.advanceTimersByTime(99)'],
  ]) {
    assert.ok(original.includes(right), right);
    writeFileSync(spec, original.replace(right, wrong));
    assert.equal(runSpec(), 1, wrong);
  }
});
