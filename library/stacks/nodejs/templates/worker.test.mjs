// library-expected: worker-protocol
import test from 'node:test';
import assert from 'node:assert/strict';
import { getEventListeners } from 'node:events';
import { runWorker } from '../src/workers/{{name}}.mjs';
test('worker-protocol', async () => {
  assert.equal(await runWorker(4), 10);
  await assert.rejects(runWorker(-1));
  await assert.rejects(runWorker(1, { workerUrl: new URL('data:text/javascript,process.exit(0)') }), /Worker/);
  const controller = new AbortController();
  const pending = runWorker(1, { signal: controller.signal, workerUrl: new URL('data:text/javascript,setInterval(() => {}, 1000)') });
  controller.abort();
  await assert.rejects(pending);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0, 'abort listener removed');
});
