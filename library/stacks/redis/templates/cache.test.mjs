// library-expected: templates/cache.test.mjs::one-load-for-readers-at-the-same-time
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { createCache } from '../src/cache.ts';

const TTL_MS = 60_000;

async function withClient(run) {
  const client = createClient({
    url: process.env.DATABASE_URL,
    socket: { reconnectStrategy: false },
  }).on('error', () => {});
  try {
    await client.connect();
    await run(client);
  } finally {
    if (client.isOpen) await client.close();
  }
}

const unexpected = (error) => assert.fail(error);

test('templates/cache.test.mjs::one-load-for-readers-at-the-same-time', async () => {
  await withClient(async (client) => {
    const read = createCache(client, { ttlMs: TTL_MS, onError: unexpected });
    const { promise, resolve } = Promise.withResolvers();
    let loads = 0;
    const load = () => {
      loads += 1;
      return promise;
    };
    const readers = [read('product', load), read('product', load)];
    await client.ping();
    resolve('tea');
    assert.deepEqual([await Promise.all(readers), loads], [['tea', 'tea'], 1]);
    const remaining = await client.pTTL('product');
    assert.ok(remaining > 0 && remaining <= TTL_MS);
  });
});

test('an empty value is a hit', async () => {
  await withClient(async (client) => {
    const read = createCache(client, { ttlMs: TTL_MS, onError: unexpected });
    await client.set('note', '');
    assert.equal(await read('note', async () => assert.fail('loaded again')), '');
  });
});

test('a broken cache is reported and the source still answers', async () => {
  await withClient(async (client) => {
    const errors = [];
    const read = createCache(client, { ttlMs: TTL_MS, onError: (error) => errors.push(error) });
    await client.close();
    assert.equal(await read('product', async () => 'tea'), 'tea');
    assert.equal(errors.length, 2);
  });
});

test('a failed load reaches the caller and is tried again', async () => {
  await withClient(async (client) => {
    const read = createCache(client, { ttlMs: TTL_MS, onError: unexpected });
    const fail = async () => {
      throw new Error('source is down');
    };
    await assert.rejects(read('order', fail), /source is down/);
    assert.equal(await read('order', async () => 'tea'), 'tea');
  });
});
