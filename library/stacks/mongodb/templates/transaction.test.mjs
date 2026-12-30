// library-expected: templates/transaction.test.mjs::both-changes-stay-after-a-conflict
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MongoClient } from 'mongodb';
import { TransferRefused, transfer } from '../src/db/transfer.ts';

async function withAccounts(run) {
  const client = new MongoClient(process.env.DATABASE_URL, { monitorCommands: true });
  try {
    await client.connect();
    const accounts = await client.db().createCollection('accounts');
    await accounts.insertMany([
      { _id: 'lan', balance: 100 },
      { _id: 'minh', balance: 0 },
    ]);
    const balances = async () =>
      (await accounts.find().sort({ _id: 1 }).toArray()).map((account) => account.balance);
    await run(client, balances);
  } finally {
    await client.db().dropCollection('accounts');
    await client.close();
  }
}

test('templates/transaction.test.mjs::both-changes-stay-after-a-conflict', async () => {
  await withAccounts(async (client, balances) => {
    const { promise: conflict, resolve } = Promise.withResolvers();
    client.on('commandFailed', (event) => {
      if (event.failure.codeName === 'WriteConflict') resolve('conflict');
    });
    const moving = await client.withSession(async (session) => {
      session.startTransaction();
      const accounts = client.db().collection('accounts');
      await accounts.updateOne({ _id: 'lan' }, { $inc: { balance: 5 } }, { session });
      const started = transfer(client, { from: 'lan', to: 'minh', amount: 20 });
      const settled = started.then(
        () => 'done',
        (error) => error.codeName,
      );
      await Promise.race([conflict, settled]);
      await session.commitTransaction();
      return settled;
    });
    assert.deepEqual([moving, await balances()], ['done', [85, 20]]);
  });
});

test('a refused transfer changes no account', async () => {
  await withAccounts(async (client, balances) => {
    const unknown = transfer(client, { from: 'lan', to: 'nobody', amount: 20 });
    await assert.rejects(unknown, TransferRefused);
    const tooMuch = transfer(client, { from: 'minh', to: 'lan', amount: 20 });
    await assert.rejects(tooMuch, TransferRefused);
    assert.deepEqual(await balances(), [100, 0]);
  });
});
