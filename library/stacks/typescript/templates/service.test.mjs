import assert from 'node:assert/strict';
import test from 'node:test';
import { get } from '../src/{{name}}-service.ts';

test('service returns found value', async () => {
  assert.deepEqual(await get(async () => 'Ada', '1'), { ok: true, value: 'Ada' });
});
test('service reports missing value', async () => {
  assert.deepEqual(await get(async () => null, '1'), { ok: false, code: 'not_found' });
});
test('service preserves unexpected failures', async () => {
  await assert.rejects(get(async () => { throw new Error('offline'); }, '1'), { message: 'offline' });
});
