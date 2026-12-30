// library-expected: resource-lifecycle
import test from 'node:test';
import assert from 'node:assert/strict';

async function serve(events) {
  events.push('open');
  events.push('ready');
  return () => {
    events.push('close');
  };
}

test('resource-lifecycle', async () => {
  const events = [];
  const stop = await serve(events);
  stop();
  stop();
  assert.deepEqual(events, ['open', 'ready', 'close']);
});
