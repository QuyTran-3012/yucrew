// library-expected: templates/repository.test.mjs::account-repository
import { test } from 'node:test';
import assert from 'node:assert/strict';
import pg from 'pg';
import { drizzle } from 'drizzle-orm/node-postgres';
import { listAccounts, renameAccount } from '../src/accounts/repository.ts';

test('templates/repository.test.mjs::account-repository', async () => {
  const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
  try {
    const db = drizzle(pool);
    assert.deepEqual(await listAccounts(db, 'name'), [
      { id: 2, name: 'An' }, { id: 3, name: 'An' }, { id: 1, name: 'Mai' },
    ]);
    assert.deepEqual((await listAccounts(db, 'id')).map(row => row.id), [1, 2, 3]);
    await assert.rejects(async () => await listAccounts(db, 'name; DROP TABLE accounts'), /INVALID_SORT/);
    await assert.rejects(async () => await renameAccount(db, 999, 'X'), /ACCOUNT_NOT_FOUND/);
    await assert.rejects(async () => await db.transaction(async tx => {
      await renameAccount(tx, 1, 'Changed');
      throw new Error('ROLLBACK');
    }), /ROLLBACK/);
    assert.equal((await listAccounts(db, 'id'))[0].name, 'Mai');
    await renameAccount(db, 1, 'New');
    assert.equal((await listAccounts(db, 'id'))[0].name, 'New');
  } finally {
    await pool.end();
  }
});
