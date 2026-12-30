// library-expected: templates/migration.test.mjs::migration-preserves-rows
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DataSource } from 'typeorm';
import { AddStatus1700000000000 } from '../src/database/migrations/1700000000000-add-status.ts';

test('templates/migration.test.mjs::migration-preserves-rows', async () => {
  const db = new DataSource({ type: 'postgres', url: process.env.DATABASE_URL, migrations: [AddStatus1700000000000] });
  await db.initialize();
  try {
    await db.runMigrations();
    assert.deepEqual(await db.query('SELECT id, status FROM orders ORDER BY id'), [
      { id: 1, status: 'pending' }, { id: 2, status: 'pending' },
    ]);
    await assert.rejects(db.query('INSERT INTO orders (id, status) VALUES (3, NULL)'), e => e.driverError.code === '23502');
    await db.undoLastMigration();
    assert.deepEqual(await db.query('SELECT id FROM orders ORDER BY id'), [{ id: 1 }, { id: 2 }]);
    assert.equal((await db.query("SELECT count(*)::int AS count FROM information_schema.columns WHERE table_name = 'orders' AND column_name = 'status'"))[0].count, 0);
  } finally {
    await db.destroy();
  }
});
