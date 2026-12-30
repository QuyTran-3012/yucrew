// library-expected: cases/03.test.mjs::old-price-does-not-return
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { changePrice, readPrice } from '../src/price.mjs';

async function withClients(count, run) {
  const clients = Array.from({ length: count }, () =>
    createClient({ url: process.env.DATABASE_URL, socket: { reconnectStrategy: false } }).on(
      'error',
      () => {},
    ),
  );
  try {
    await Promise.all(clients.map((client) => client.connect()));
    await run(...clients);
  } finally {
    for (const client of clients) if (client.isOpen) await client.close();
  }
}

function priceTable(prices, afterRead = async () => {}) {
  return {
    async findPrice(id) {
      const price = prices.get(id);
      await afterRead();
      return price;
    },
    async savePrice(id, price) {
      prices.set(id, price);
    },
  };
}

test('cases/03.test.mjs::old-price-does-not-return', async () => {
  await withClients(2, async (reader, writer) => {
    let changed = false;
    // Giá đổi sau khi người đọc đã lấy giá cũ từ cơ sở dữ liệu.
    const database = priceTable(new Map([[5, 100]]), async () => {
      if (changed) return;
      changed = true;
      await changePrice(writer, database, 5, 90);
    });
    await readPrice(reader, database, 5);
    assert.equal(await readPrice(reader, database, 5), 90);
  });
});

test('an unchanged price is read once', async () => {
  await withClients(1, async (client) => {
    let reads = 0;
    const database = priceTable(new Map([[6, 40]]), async () => {
      reads += 1;
    });
    assert.equal(await readPrice(client, database, 6), 40);
    assert.equal(await readPrice(client, database, 6), 40);
    assert.equal(reads, 1);
  });
});
