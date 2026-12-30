// library-expected: cases/01.test.mjs::rollback-keeps-balance
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { drizzle } from 'drizzle-orm/node-postgres';
import { accounts, transfer } from '../src/transfer.ts';

test('cases/01.test.mjs::rollback-keeps-balance', async () => {
  const writer = new pg.Pool({ connectionString: process.env.DATABASE_URL, max: 2 });
  const reader = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  try {
    await assert.rejects(transfer(drizzle(writer)));
    const rows = await drizzle(reader).select().from(accounts);
    assert.equal(rows[0].balance, 20, 'rollback-keeps-balance');
  } finally {
    await writer.end();
    await reader.end();
  }
});
