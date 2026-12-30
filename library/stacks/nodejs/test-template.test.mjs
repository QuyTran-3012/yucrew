import test from 'node:test';
import assert from 'node:assert/strict';

// Thay resource và bước chuẩn bị bằng tài nguyên của dịch vụ.
function createService(events, failStart = false) {
  let resource = null;
  async function stop() {
    if (resource !== null) {
      resource = null;
      events.push('close');
    }
  }
  async function start() {
    resource = {};
    events.push('open');
    try {
      await Promise.resolve();
      if (failStart) throw new Error('start failed');
      events.push('ready');
    } catch (error) {
      await stop();
      throw error;
    }
  }
  return { start, stop };
}

// Thay các sự kiện bằng thứ tự thực tế, không dùng thời gian làm oracle.
test('stop releases the resource once', async () => {
  const events = [];
  const service = createService(events);
  await service.start();
  await service.stop();
  await service.stop();
  assert.deepEqual(events, ['open', 'ready', 'close']);
});

test('failed start releases the resource once', async () => {
  const events = [];
  const service = createService(events, true);
  await assert.rejects(service.start(), /start failed/);
  assert.deepEqual(events, ['open', 'close']);
  await service.stop();
  assert.deepEqual(events, ['open', 'close']);
});
