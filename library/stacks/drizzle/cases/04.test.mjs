// library-expected: cases/04.test.mjs::migration-preserves-rows
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { fileURLToPath } from 'node:url';
import { drizzle } from 'drizzle-orm/node-postgres';
import { migrate } from 'drizzle-orm/node-postgres/migrator';
import { readMigrationFiles } from 'drizzle-orm/migrator';

test('cases/04.test.mjs::migration-preserves-rows', async () => {
  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  const db = drizzle(pool);
  const config = { migrationsFolder: fileURLToPath(new URL('../drizzle', import.meta.url)) };
  try {
    const [initial] = readMigrationFiles(config);
    await db.dialect.migrate([initial], db.session, config);
    await pool.query("INSERT INTO projects (id, name) VALUES (1, 'One'), (2, 'Two')");
    try {
      await migrate(db, config);
    } catch {
      // Đọc trạng thái sau lần nâng cấp thất bại.
    }
    const columns = await pool.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'projects' AND column_name = 'status'");
    const rows = columns.rowCount
      ? (await pool.query('SELECT id, name, status FROM projects ORDER BY id')).rows
      : (await pool.query('SELECT id, name FROM projects ORDER BY id')).rows;
    assert.deepEqual(rows, [
      { id: 1, name: 'One', status: 'active' },
      { id: 2, name: 'Two', status: 'active' },
    ], 'migration-preserves-rows');
    const nullable = await pool.query("SELECT is_nullable FROM information_schema.columns WHERE table_name = 'projects' AND column_name = 'status'");
    assert.equal(nullable.rows[0].is_nullable, 'NO');
  } finally {
    await pool.end();
  }
});
