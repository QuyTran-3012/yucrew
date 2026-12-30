// library-expected: templates/client.test.mjs::client-lifecycle
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { sql } from 'drizzle-orm';
import { createDb } from '../src/db/client.ts';

test('templates/client.test.mjs::client-lifecycle', async () => {
  assert.throws(() => createDb('  '), /DATABASE_URL_REQUIRED/);
  const client = createDb(process.env.DATABASE_URL);
  try {
    const result = await client.db.execute(sql`select 1 as value`);
    assert.equal(result.rows[0].value, 1);
    assert.equal(client.pool.options.max, 4);
    assert.equal(client.pool.options.connectionTimeoutMillis, 3000);
    assert.equal(client.pool.options.idleTimeoutMillis, 10000);
    assert.equal(client.pool.options.statement_timeout, 5000);
  } finally {
    const closing = client.close();
    assert.strictEqual(client.close(), closing);
    await closing;
  }
});
