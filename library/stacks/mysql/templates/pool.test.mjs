// library-expected: templates/pool.test.mjs::one-statement-for-each-query
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createDatabasePool } from '../src/db/pool.ts';

async function withPool(run) {
  const pool = createDatabasePool(process.env.DATABASE_URL);
  try {
    await run(pool);
  } finally {
    await pool.end();
  }
}

test('templates/pool.test.mjs::one-statement-for-each-query', async () => {
  await withPool(async (pool) => {
    await assert.rejects(pool.query('SELECT 1; SELECT 2'), { errno: 1064 });
  });
});

test('names keep every character', async () => {
  await withPool(async (pool) => {
    const [[row]] = await pool.execute('SELECT ? AS name', ['Nguyễn 🍵']);
    assert.equal(row.name, 'Nguyễn 🍵');
  });
});

test('callers above the limits are refused at once', async () => {
  await withPool(async (pool) => {
    const held = await Promise.all(Array.from({ length: 4 }, () => pool.getConnection()));
    const waiting = Array.from({ length: 16 }, () => pool.getConnection());
    await assert.rejects(pool.getConnection(), /Queue limit reached/);
    for (const connection of held) connection.release();
    for (const request of waiting) (await request).release();
  });
});
