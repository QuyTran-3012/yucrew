import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadResource } from '../src/features/{{name}}/{{name}}-api.ts';
test('validates-response-and-propagates-abort', async () => {
  const controller = new AbortController(); let seen;
  const data = await loadResource('1', controller.signal, async (_url, init) => { seen = init.signal; return new Response(JSON.stringify({ id: '1', name: 'One' })); });
  assert.deepEqual(data, { id: '1', name: 'One' }); assert.equal(seen, controller.signal);
  await assert.rejects(loadResource('1', controller.signal, async () => new Response('', { status: 500 })));
  await assert.rejects(loadResource('1', controller.signal, async () => new Response(JSON.stringify({ id: 1, name: 'One' })) ), /Invalid response/, 'reject-invalid-shape');
  controller.abort();
  await assert.rejects(loadResource('1', controller.signal, async (_url, init) => { if (init.signal.aborted) throw new Error('aborted'); }));
});
