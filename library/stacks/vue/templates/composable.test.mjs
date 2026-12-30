import { test } from 'node:test';
import assert from 'node:assert/strict';
import { effectScope, nextTick, ref } from 'vue';
import { useResource } from '../src/features/{{name}}/use-{{name}}.ts';
test('cancels-and-ignores-stale', async () => {
  const id = ref('a'), calls = [];
  const load = (id, signal) => new Promise((resolve, reject) => calls.push({ id, signal, resolve, reject }));
  const scope = effectScope();
  const result = scope.run(() => useResource(() => id.value, load));
  id.value = 'b'; await nextTick();
  assert.equal(calls[0].signal.aborted, true);
  calls[1].resolve('new'); await Promise.resolve();
  calls[0].resolve('old'); await Promise.resolve();
  assert.equal(result.data.value, 'new', 'stale-answer');
  id.value = 'c'; await nextTick();
  calls[2].reject(new Error('failure')); await Promise.resolve();
  assert.equal(result.error.value?.message, 'failure', 'keeps-cause');
  scope.stop(); assert.equal(calls[2].signal.aborted, true);
});

test('dispose-cancels-pending', async () => {
  let resolve, signal;
  const scope = effectScope();
  const result = scope.run(() => useResource(() => 'a', (_id, s) => { signal = s; return new Promise(r => resolve = r); }));
  scope.stop();
  assert.equal(signal.aborted, true);
  resolve('late'); await Promise.resolve();
  assert.equal(result.data.value, null);
});
