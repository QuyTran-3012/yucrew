// library-expected: templates/client.test.mjs::client-lifecycle
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createDb } from '../src/db/client.ts';

test('templates/client.test.mjs::client-lifecycle', async () => {
  assert.throws(() => createDb('  '), /DATABASE_URL_REQUIRED/);
  const db = createDb(process.env.DATABASE_URL);
  try {
    const rows = await db.$queryRaw`SELECT 1 AS value`;
    assert.equal(rows[0].value, 1);
  } finally {
    await db.$disconnect();
  }
});
