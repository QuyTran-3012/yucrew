// library-expected: cases/04.test.mjs::migration-preserves-rows
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { open, Initial, AddStatus } from '../src/migrations.ts';

test('cases/04.test.mjs::migration-preserves-rows', async () => {
  const source = await open([Initial]);
  try {
    await source.runMigrations();
    await source.query("INSERT INTO accounts (id, label) VALUES (1, 'Lan'), (2, 'Minh')");
    const oldRows = await source.query('SELECT id, label FROM accounts ORDER BY id');
    await source.destroy();
    const upgraded = await open([Initial, AddStatus]);
    try {
      await upgraded.runMigrations();
      const rows = await upgraded.query('SELECT id, label FROM accounts ORDER BY id');
      assert.deepEqual(rows, oldRows, 'migration-preserves-rows');
      const statuses = await upgraded.query('SELECT status FROM accounts ORDER BY id');
      assert.deepEqual(statuses.map((row) => row.status), ['active', 'active']);
    } finally {
      await upgraded.destroy();
    }
  } finally {
    if (source.isInitialized) await source.destroy();
  }
});
