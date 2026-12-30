import assert from 'node:assert/strict';
import test from 'node:test';
import { load } from '../src/{{name}}-client.ts';

test('client accepts checked answer', async () => {
  assert.deepEqual(await load(async () => ({ name: 'Ada' }), new AbortController().signal, 1000), { name: 'Ada' });
});
test('client refuses invalid answer', async () => {
  await assert.rejects(load(async () => ({ name: 3 }), new AbortController().signal, 1000), { message: 'invalid_response' });
});
test('client cancels and propagates failure', async () => {
  const controller = new AbortController();
  controller.abort(new Error('cancelled'));
  await assert.rejects(load(async () => ({ name: 'Ada' }), controller.signal, 1000), { message: 'cancelled' });
  await assert.rejects(load(async () => { throw new Error('offline'); }, new AbortController().signal, 1000), { message: 'offline' });
});
test('client timeout aborts transport', async () => {
  let signal;
  const transport = (s) => { signal = s; return new Promise((resolve, reject) => s.addEventListener('abort', () => reject(s.reason), { once: true })); };
  await assert.rejects(load(transport, new AbortController().signal, 5), { message: 'timeout' });
  assert.equal(signal.aborted, true);
});
test('client timeout settles even if transport ignores cancellation', async () => {
  await assert.rejects(load(() => new Promise(() => {}), new AbortController().signal, 5), { message: 'timeout' });
});
