// library-expected: cases/04.test.mjs::reports-partial-insert
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MongoClient } from 'mongodb';
import { importOrders } from '../orders.mjs';

test('cases/04.test.mjs::reports-partial-insert', async () => {
  const client = new MongoClient(process.env.DATABASE_URL);
  try {
    await client.connect();
    const orders = await client.db().createCollection('orders');
    await orders.createIndex({ reference: 1 }, { unique: true });
    const result = await importOrders(orders, ['A', 'A', 'B']);
    assert.equal(result.inserted, await orders.countDocuments());
    assert.equal(result.inserted, 1);
    assert.equal(await orders.countDocuments({ reference: 'B' }), 0);
  } finally {
    await client.close();
  }
});
