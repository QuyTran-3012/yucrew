// library-expected: templates/lock.test.mjs::ownership
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { acquire, release } from '../src/lock.ts';

test('templates/lock.test.mjs::ownership', async () => {
  const clients = Array.from({ length: 2 }, () => createClient({
    url: process.env.DATABASE_URL, socket: { reconnectStrategy: false },
  }).on('error', () => {}));
  try {
    await Promise.all(clients.map((client) => client.connect()));
    const [first, second] = clients;
    const owner = await acquire(first, 'report', 60000);
    assert.ok(owner);
    assert.ok(await first.pTTL('report') > 0);
    assert.equal(await acquire(second, 'report', 60000), null);
    await first.pExpireAt('report', 1);
    const next = await acquire(second, 'report', 60000);
    assert.ok(next);
    assert.notEqual(owner, next);
    assert.equal(await release(first, 'report', owner), false);
    assert.equal(await second.get('report'), next);
    assert.equal(await release(second, 'report', next), true);
    assert.equal(await release(second, 'report', next), false);
  } finally {
    for (const client of clients) if (client.isOpen) await client.close();
  }
});
