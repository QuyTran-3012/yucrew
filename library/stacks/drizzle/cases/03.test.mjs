// library-expected: cases/03.test.mjs::concurrent-name-conflict
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { drizzle } from 'drizzle-orm/node-postgres';
import { createMember, members } from '../src/members.ts';

test('cases/03.test.mjs::concurrent-name-conflict', async () => {
  const first = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  const second = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  try {
    const db = drizzle(first);
    const other = drizzle(second);
    let result;
    try {
      result = await createMember(db, 'Lan', async () => {
        await other.insert(members).values({ name: 'Lan' });
      });
    } catch {
      result = 'threw';
    }
    assert.equal(result, 'conflict', 'concurrent-name-conflict');
    assert.equal((await other.select().from(members)).length, 1);
    await assert.rejects(createMember(db, 'Mai', async () => { throw new Error('unavailable'); }), /unavailable/);
    await assert.rejects(createMember(db, 'Mai', async () => {
      await second.query("INSERT INTO members (name, alias) VALUES ('Other', 'shared')");
    }, 'shared'), (error) => error.cause?.code === '23505' && error.cause?.constraint === 'members_alias_key');
  } finally {
    await first.end();
    await second.end();
  }
});
