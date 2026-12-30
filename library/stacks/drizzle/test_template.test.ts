import { test } from 'node:test';
import assert from 'node:assert/strict';
import { drizzle } from 'drizzle-orm/node-postgres';
import { sql } from 'drizzle-orm';
import { pgTable, serial, text, unique } from 'drizzle-orm/pg-core';
import pg from 'pg';
// Thay schema theo dự án.
const members = pgTable('members', {
  id: serial().primaryKey(), name: text().notNull(),
}, (table) => [unique('members_name_key').on(table.name)]);

test('member-rollback', async () => {
  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  try {
    const db = drizzle(pool);
    await assert.rejects(db.transaction(async (tx) => {
      await tx.execute(sql`create table members (id serial primary key, name text not null
        constraint members_name_key unique)`);
      const inserted = await tx.insert(members).values({ name: 'Lan' }).returning();
      assert.equal(inserted[0].name, 'Lan');
      await assert.rejects(tx.insert(members).values({ name: 'Lan' }), ({ cause }) =>
        cause.code === '23505' && cause.constraint === 'members_name_key');
      throw new Error('rollback');
    }), /rollback/);
    const result = await db.execute(sql`select to_regclass('members') as name`);
    assert.equal(result.rows[0].name, null);
  } finally {
    await pool.end();
  }
});
