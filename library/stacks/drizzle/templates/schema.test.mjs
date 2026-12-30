// library-expected: templates/schema.test.mjs::schema-constraints
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { drizzle } from 'drizzle-orm/node-postgres';
import { getTableConfig } from 'drizzle-orm/pg-core';
import { accounts, events } from '../src/db/schema.ts';

test('templates/schema.test.mjs::schema-constraints', async () => {
  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  try {
    const db = drizzle(pool);
    assert.ok(accounts, 'schema-constraints');
    const config = getTableConfig(accounts);
    assert.equal(config.indexes[0].config.name, 'accounts_name_uidx');
    assert.equal(config.checks[0].name, 'accounts_name_nonempty');
    assert.equal(getTableConfig(events).foreignKeys.length, 1);
    const [account] = await db.insert(accounts).values({ name: 'Lan' }).returning();
    assert.equal(account.balance, '0.00');
    assert.ok(account.createdAt instanceof Date);
    await assert.rejects(async () => await db.insert(accounts).values({ name: 'Lan' }), e => e.cause?.code === '23505');
    await assert.rejects(async () => await db.insert(accounts).values({ name: '' }), e => e.cause?.code === '23514');
    await assert.rejects(async () => await db.insert(events).values({ accountId: -1, label: 'x' }), e => e.cause?.code === '23503');
  } finally {
    await pool.end();
  }
});
