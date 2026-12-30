// library-expected: cases/01.test.mjs::repeated-request-changes-nothing
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MongoClient } from 'mongodb';
import { transfer } from '../src/transfer.mjs';

async function withAccounts(run) {
  const client = await new MongoClient(process.env.DATABASE_URL).connect();
  try {
    await client.db().createCollection('transfers');
    const accounts = await client.db().createCollection('accounts');
    await accounts.deleteMany({});
    await client.db().collection('transfers').deleteMany({});
    await accounts.insertMany([
      { _id: 'lan', balance: 200 },
      { _id: 'minh', balance: 10 },
    ]);
    const balances = async () =>
      (await accounts.find().sort({ _id: 1 }).toArray()).map((account) => account.balance);
    await run(client, balances);
  } finally {
    await client.close();
  }
}

test('cases/01.test.mjs::repeated-request-changes-nothing', async () => {
  await withAccounts(async (client, balances) => {
    const order = { requestId: 'request-1', from: 'lan', to: 'minh', amount: 50 };
    await transfer(client, order);
    await assert.rejects(transfer(client, order), { code: 11000 });
    assert.deepEqual(await balances(), [150, 60]);
  });
});

test('transfer without enough money is refused', async () => {
  await withAccounts(async (client, balances) => {
    const order = { requestId: 'request-2', from: 'minh', to: 'lan', amount: 50 };
    await assert.rejects(transfer(client, order), /insufficient balance/);
    assert.deepEqual(await balances(), [200, 10]);
  });
});
