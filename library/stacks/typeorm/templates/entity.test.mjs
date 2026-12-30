// library-expected: templates/entity.test.mjs::entity-constraints
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DataSource } from 'typeorm';
import { Account, Entry } from '../src/accounts/account.entity.ts';

test('templates/entity.test.mjs::entity-constraints', async () => {
  const db = new DataSource({ type: 'postgres', url: process.env.DATABASE_URL, entities: [Account, Entry] });
  await db.initialize();
  try {
    const account = db.getMetadata(Account);
    const entry = db.getMetadata(Entry);
    assert.equal(account.uniques[0].name, 'uq_account_external_key');
    assert.equal(account.checks[0].name, 'ck_account_balance');
    assert.equal(entry.foreignKeys[0].name, 'fk_entry_account');
    const accounts = db.getRepository(Account);
    assert.equal(new Account().entries, undefined);
    await accounts.insert({ id: 'a', externalKey: 'one', balance: '123456789012345678.90' });
    assert.equal((await accounts.findOneByOrFail({ id: 'a' })).balance, '123456789012345678.90');
    await assert.rejects(accounts.insert({ id: 'b', externalKey: 'one', balance: '1' }), e => e.driverError.code === '23505' && e.driverError.constraint === 'uq_account_external_key');
    await assert.rejects(accounts.insert({ id: 'c', externalKey: 'two', balance: '-1' }), e => e.driverError.code === '23514' && e.driverError.constraint === 'ck_account_balance');
    await assert.rejects(db.getRepository(Entry).insert({ id: 'e', accountId: 'missing' }), e => e.driverError.code === '23503' && e.driverError.constraint === 'fk_entry_account');
  } finally {
    await db.destroy();
  }
});
