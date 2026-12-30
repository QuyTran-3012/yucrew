// library-expected: templates/rate-limit.test.mjs::window
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { consume } from '../src/rate-limit.ts';

test('templates/rate-limit.test.mjs::window', async () => {
  const clients = Array.from({ length: 2 }, () => createClient({
    url: process.env.DATABASE_URL, socket: { reconnectStrategy: false },
  }).on('error', () => {}));
  try {
    await Promise.all(clients.map((client) => client.connect()));
    const [first, second] = clients;
    assert.equal(await consume(first, 'requests', 2, 60000), true);
    assert.equal(await consume(second, 'requests', 2, 60000), true);
    assert.equal(await consume(first, 'requests', 2, 60000), false);
    assert.equal(await first.get('requests'), '3');
    assert.ok(await first.pTTL('requests') > 0);
    await first.pExpireAt('requests', 1);
    assert.equal(await consume(second, 'requests', 2, 60000), true);
    await assert.rejects(consume(first, 'invalid', 0, 60000));
    await assert.rejects(consume(first, 'invalid', 2, -1));
    assert.equal(await first.exists('invalid'), 0);
    await first.set('wrong-type', 'text');
    await assert.rejects(consume(first, 'wrong-type', 2, 60000), /integer/);
  } finally {
    for (const client of clients) if (client.isOpen) await client.close();
  }
});
