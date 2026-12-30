// library-expected: cases/01.test.mjs::late-worker-keeps-the-lock-of-the-next
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { acquireLock, releaseLock } from '../src/lock.mjs';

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

test('cases/01.test.mjs::late-worker-keeps-the-lock-of-the-next', async () => {
  await withClients(2, async (slow, next) => {
    const slowToken = await acquireLock(slow, 'month-report', 60_000);
    // Hạn khóa đã qua trong lúc worker đầu còn đang làm.
    await slow.pExpireAt('lock:month-report', 1);
    assert.ok(await acquireLock(next, 'month-report', 60_000));
    await releaseLock(slow, 'month-report', slowToken);
    assert.equal(await acquireLock(slow, 'month-report', 60_000), null);
  });
});

test('the owner can release its lock', async () => {
  await withClients(1, async (client) => {
    const token = await acquireLock(client, 'day-report', 60_000);
    assert.equal(await acquireLock(client, 'day-report', 60_000), null);
    assert.equal(await releaseLock(client, 'day-report', token), true);
    assert.ok(await acquireLock(client, 'day-report', 60_000));
  });
});
