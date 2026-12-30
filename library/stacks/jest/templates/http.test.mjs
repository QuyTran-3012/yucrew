// library-expected: templates/http.test.mjs::http-spec
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const source = 'src/handler.ts';
const faults = [
  ["res.statusCode = 405;", "res.statusCode = 200;"],
  ["items: ['book']", "items: []"],
  ["error: 'not found'", "error: 'unknown'"],
];

function runSpec() {
  return spawnSync(process.execPath, ['node_modules/jest/bin/jest.js', '--runInBand'], {
    encoding: 'utf8',
  }).status;
}

test('templates/http.test.mjs::http-spec', () => {
  const original = readFileSync(source, 'utf8');
  assert.equal(runSpec(), 0, 'the spec accepts the right source');
  for (const [right, wrong] of faults) {
    assert.ok(original.includes(right), right);
    writeFileSync(source, original.replace(right, wrong));
    assert.equal(runSpec(), 1, `the spec refuses: ${wrong}`);
  }
});
