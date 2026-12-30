// library-expected: ready-after-config
import test from 'node:test';
import assert from 'node:assert/strict';
import { start } from '../sample.mjs';

test('ready-after-config', async () => {
  let complete;
  const events = [];
  start(callback => { complete = callback; }, value => events.push(value));
  await new Promise(resolve => process.nextTick(resolve));
  complete(null, { name: 'client' });
  assert.deepEqual(events, [{ config: { name: 'client' } }]);
});
