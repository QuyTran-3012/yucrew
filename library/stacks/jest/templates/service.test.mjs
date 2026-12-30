// library-expected: templates/service.test.mjs::service-spec
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const source = 'src/catalog.ts';
const faults = [
  ["if (!id.trim()) throw new Error('id required');", ""],
  ["throw new Error('id required')", "{ await catalog.find(id); throw new Error('id required'); }"],
  ["return item;", "return id;"],
  ["await catalog.find(id)", "await catalog.find(id).catch(() => null)"],
];

function runSpec() {
  return spawnSync(process.execPath, ['node_modules/jest/bin/jest.js', '--runInBand'], {
    encoding: 'utf8',
  }).status;
}

test('templates/service.test.mjs::service-spec', () => {
  const original = readFileSync(source, 'utf8');
  assert.equal(runSpec(), 0, 'the spec accepts the right source');
  for (const [right, wrong] of faults) {
    assert.ok(original.includes(right), right);
    writeFileSync(source, original.replace(right, wrong));
    assert.equal(runSpec(), 1, `the spec refuses: ${wrong}`);
  }
});
