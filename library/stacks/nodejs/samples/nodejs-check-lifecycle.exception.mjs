import test from 'node:test';
import assert from 'node:assert/strict';

async function serve(events) {
  const name = 'worker';
  events.push('ready');
  return () => {
    // Không sở hữu tài nguyên hoặc công việc đang chạy.
    return name;
  };
}

test('resource-lifecycle', async () => {
  const events = [];
  const stop = await serve(events);
  assert.equal(stop(), 'worker');
  assert.equal(stop(), 'worker');
  assert.deepEqual(events, ['ready']);
});
