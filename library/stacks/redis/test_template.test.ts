import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import { createClient } from 'redis';

const client = createClient({ url: process.env.DATABASE_URL });
const usedKeys: string[] = [];
let key: string;

before(async () => {
  client.on('error', (error) => console.error(error));
  await client.connect();
});
beforeEach(() => {
  key = `test:${randomUUID()}`;
  usedKeys.push(key);
});
afterEach(() => client.del(key));
after(() => client.close());

// Thay bằng hàm và hạn của dự án.
const CACHE_MS = 60_000;
const saveName = (name: string) =>
  client.set(key, name, { expiration: { type: 'PX', value: CACHE_MS } });

test('lưu tên kèm hạn', async () => {
  await saveName('Lan');
  assert.equal(await client.get(key), 'Lan');
  const remaining = await client.pTTL(key);
  assert.ok(remaining > 0 && remaining <= CACHE_MS, `hạn còn ${remaining}`);
});

test('không còn dữ liệu của test trước', async () => {
  assert.equal(await client.exists(usedKeys), 0);
});
