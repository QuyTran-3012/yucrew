// library-expected: templates/auth.test.mjs::auth-state
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { once } from 'node:events';

test('templates/auth.test.mjs::auth-state', async () => {
  const root = mkdtempSync(join(tmpdir(), 'auth-check-'));
  const server = spawn(process.execPath, ['tests/server.mjs'], { stdio: ['ignore', 'pipe', 'inherit'] });
  try {
    const [chunk] = await once(server.stdout, 'data');
    const url = `http://127.0.0.1:${chunk.toString().trim()}`;
    writeFileSync(join(root, 'other-owner'), 'keep');
    for (const variant of ['good', 'no-cookie', 'unauthorized']) {
      const run = spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test', '--timeout=4000'], {
        encoding: 'utf8', env: { ...process.env, TMPDIR: root, SERVER_URL: url, AUTH_VARIANT: variant },
      });
      assert.equal(run.status, variant === 'good' ? 0 : 1, `auth rejects ${variant}`);
      assert.deepEqual(readdirSync(root).filter(name => name.startsWith('pw-auth-')), [], 'owner removes auth state');
    }
  } finally {
    server.kill();
    rmSync(root, { recursive: true, force: true });
  }
});
