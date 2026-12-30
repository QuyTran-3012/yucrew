// library-expected: server-lifecycle
import test from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createService } from '../src/adapters/{{name}}-server.mjs';

async function serve(handle, options) {
  const errors = [];
  const service = createService(handle, (error) => errors.push(error.message), options);
  service.server.listen(0, '127.0.0.1');
  await once(service.server, 'listening');
  const url = `http://127.0.0.1:${service.server.address().port}`;
  return { ...service, errors, url, send: (body, init) => fetch(url, { method: 'POST', body, ...init }) };
}

test('server-lifecycle', async () => {
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const s = await serve(async (body) => {
    if (body === 'fail') throw new Error('private');
    if (body === 'wait') { entered.resolve(); await release.promise; }
    return body;
  }, { limit: 4 });
  assert.equal(await (await s.send('ok')).text(), 'ok');
  assert.equal((await s.send('12345')).status, 413, 'body-limit');
  assert.deepEqual(s.errors, []);
  const failure = await s.send('fail');
  assert.equal(failure.status, 500);
  assert.equal(await failure.text(), '', 'cause-not-sent');
  assert.deepEqual(s.errors, ['private'], 'cause-reported');
  const running = s.send('wait');
  await entered.promise;
  const stopping = s.stop();
  await assert.rejects(s.send('ok'), 'no-new-work');
  release.resolve();
  assert.equal(await (await running).text(), 'wait', 'running-work-finishes');
  await stopping;
});

test('deadline-answers-even-when-work-ignores-the-signal', async () => {
  const s = await serve(() => new Promise(() => {}), { deadline: 30 });
  assert.equal((await s.send('x')).status, 504);
  assert.deepEqual(s.errors, []);
  await s.stop();
});

test('stop-is-bounded', { timeout: 5000 }, async () => {
  let seen;
  const entered = Promise.withResolvers();
  const s = await serve((_body, signal) => { seen = signal; entered.resolve(); return new Promise(() => {}); }, { shutdown: 50 });
  const running = s.send('x').then((r) => r.status, () => 'cut');
  await entered.promise;
  await s.stop();
  if (!seen.aborted) await once(seen, 'abort');
  assert.equal(await running, 'cut');
});

test('client-leaving-cancels-work', async () => {
  const entered = Promise.withResolvers();
  const cancelled = Promise.withResolvers();
  const s = await serve((_body, signal) => {
    signal.addEventListener('abort', cancelled.resolve);
    entered.resolve();
    return new Promise(() => {});
  });
  const client = new AbortController();
  const running = s.send('x', { signal: client.signal }).catch(() => {});
  await entered.promise;
  client.abort();
  await cancelled.promise;
  await running;
  await s.stop();
});
