// library-expected: cases/02.test.mjs::query-count-stays-flat
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { drizzle } from 'drizzle-orm/node-postgres';
import { listItems } from '../src/items.ts';

test('cases/02.test.mjs::query-count-stays-flat', async () => {
  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  let count = 0;
  const db = drizzle(pool, { logger: { logQuery() { count += 1; } } });
  try {
    const small = await listItems(db, [1, 2, 3]);
    const smallCount = count;
    count = 0;
    const large = await listItems(db, [1, 2, 3, 4, 5, 6]);
    assert.equal(small.length, 3);
    assert.equal(large.length, 6);
    assert.equal(count, smallCount, 'query-count-stays-flat');
  } finally {
    await pool.end();
  }
});
