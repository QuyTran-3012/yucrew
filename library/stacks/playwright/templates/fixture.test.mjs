// library-expected: templates/fixture.test.mjs::fixture-isolation
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const source = 'tests/fixtures.ts';

test('templates/fixture.test.mjs::fixture-isolation', () => {
  const root = mkdtempSync(join(tmpdir(), 'fixture-check-'));
  const original = readFileSync(source, 'utf8');
  const paths = join(root, 'paths');
  function run(red) {
    writeFileSync(paths, '');
    const result = spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test'], {
      encoding: 'utf8', env: { ...process.env, TMPDIR: root, WORKSPACES: paths, RED_SPEC: red ? 'yes' : 'no' },
    });
    const report = JSON.parse(result.stdout);
    const used = readFileSync(paths, 'utf8').trim().split('\n');
    assert.equal(result.status, red ? 1 : 0);
    assert.equal(report.stats.unexpected, red ? 1 : 0);
    assert.equal(used.length, 2);
    assert.equal(new Set(used.map(line => line.split(' ')[0])).size, 2, 'each worker has its own workspace');
    assert.equal(new Set(used.map(line => line.split(' ')[1])).size, 2, 'each test has its own workspace');
    assert.deepEqual(readdirSync(root).filter(name => name.startsWith('pw-')), [], 'owner removes workspaces');
    assert.equal(readFileSync(join(root, 'other-owner'), 'utf8'), 'keep');
  }
  try {
    writeFileSync(join(root, 'other-owner'), 'keep');
    run(false);
    run(true);
    assert.ok(original.includes('await rm(workspace, { recursive: true, force: true });'));
    writeFileSync(source, original.replace('await rm(workspace, { recursive: true, force: true });', ''));
    assert.throws(() => run(false), /owner removes workspaces/);
  } finally {
    writeFileSync(source, original);
    rmSync(root, { recursive: true, force: true });
  }
});
