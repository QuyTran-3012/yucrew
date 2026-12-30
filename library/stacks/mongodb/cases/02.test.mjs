// library-expected: cases/02.test.mjs::two-readers-never-share-the-last-book
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MongoClient } from 'mongodb';
import { reserveBook } from '../src/reservation.mjs';

async function withStock(available, run) {
  const client = await new MongoClient(process.env.DATABASE_URL).connect();
  try {
    const stock = client.db().collection('stock');
    await stock.deleteMany({});
    await stock.insertOne({ _id: 'book-1', available });
    await run(stock);
  } finally {
    await client.close();
  }
}

// Lần đọc đầu của mỗi người chỉ trả về khi cả hai đã đọc xong.
function holdReadsUntilBothArrive(stock) {
  const read = stock.findOne.bind(stock);
  const { promise, resolve } = Promise.withResolvers();
  let readers = 0;
  stock.findOne = async (...query) => {
    const document = await read(...query);
    readers += 1;
    if (readers === 2) resolve();
    await promise;
    return document;
  };
}

test('cases/02.test.mjs::two-readers-never-share-the-last-book', async () => {
  await withStock(1, async (stock) => {
    holdReadsUntilBothArrive(stock);
    const results = await Promise.all([reserveBook(stock, 'book-1'), reserveBook(stock, 'book-1')]);
    assert.deepEqual(results.sort(), [false, true]);
  });
});

test('a reservation takes one book', async () => {
  await withStock(3, async (stock) => {
    assert.equal(await reserveBook(stock, 'book-1'), true);
    assert.equal((await stock.find().next()).available, 2);
  });
});
