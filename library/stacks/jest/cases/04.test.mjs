// library-expected: cases/04.test.mjs::workers-keep-records
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';

test('cases/04.test.mjs::workers-keep-records', async () => {
  const server = spawn(process.execPath, ['store.mjs'], { stdio: ['ignore', 'pipe', 'pipe'] });
  try {
    const [data] = await once(server.stdout, 'data');
    const port = data.toString().trim();
    const run = spawnSync(process.execPath, ['node_modules/jest/bin/jest.js'], {
      encoding: 'utf8',
      timeout: 15000,
      env: { ...process.env, NODE_OPTIONS: '--experimental-vm-modules', STORE_PORT: port },
    });
    assert.equal(run.status, 0, 'both workers must retain their own records');
  } finally {
    server.kill();
    await once(server, 'exit');
  }
});
