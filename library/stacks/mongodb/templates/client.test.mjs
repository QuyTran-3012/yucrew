// library-expected: templates/client.test.mjs::a-failed-start-closes-the-client
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MongoClient } from 'mongodb';
import { connectDatabase } from '../src/db/client.ts';

test('templates/client.test.mjs::a-failed-start-closes-the-client', async (t) => {
  const close = t.mock.method(MongoClient.prototype, 'close');
  t.mock.method(MongoClient.prototype, 'connect', async () => {
    throw new Error('no primary');
  });
  await assert.rejects(connectDatabase(process.env.DATABASE_URL), /no primary/);
  assert.equal(close.mock.callCount(), 1);
});

test('one client serves callers at the same time', async () => {
  const client = await connectDatabase(process.env.DATABASE_URL);
  try {
    const visits = client.db().collection('visits');
    await Promise.all(Array.from({ length: 20 }, (_, page) => visits.insertOne({ page })));
    assert.equal(await visits.countDocuments(), 20);
  } finally {
    await client.close();
  }
});
