// library-expected: cases/02.test.mjs::changed-session-still-expires
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { changeLanguage, createSession } from '../src/session.mjs';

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

test('cases/02.test.mjs::changed-session-still-expires', async () => {
  await withClients(1, async (client) => {
    await createSession(client, 'a1', 7);
    assert.equal(await changeLanguage(client, 'a1', 'en'), true);
    assert.deepEqual(JSON.parse(await client.get('session:a1')), { userId: 7, language: 'en' });
    const remaining = await client.pTTL('session:a1');
    assert.ok(remaining > 0 && remaining <= 30 * 60 * 1000, `remaining time is ${remaining}`);
  });
});

test('an expired session is not created again', async () => {
  await withClients(1, async (client) => {
    assert.equal(await changeLanguage(client, 'gone', 'en'), false);
    assert.equal(await client.exists('session:gone'), 0);
  });
});
