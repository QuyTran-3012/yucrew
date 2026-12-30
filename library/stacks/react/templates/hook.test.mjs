import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createElement as h } from 'react';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
for (const key of ['document', 'FormData', 'HTMLElement', 'Node']) globalThis[key] = dom.window[key];
const { renderHook, waitFor, act, cleanup } = await import('@testing-library/react');
const { use{{name}} } = await import('../src/use-{{file}}.ts');
afterEach(cleanup);

const start = load => renderHook(({ load }) => use{{name}}(load), { initialProps: { load } });

test('hook ignores a late answer', async () => {
  let finish;
  const view = start(() => new Promise(resolve => { finish = resolve; }));
  assert.equal(view.result.current.status, 'loading');
  view.rerender({ load: async () => ['new'] });
  await waitFor(() => assert.deepEqual(view.result.current.items, ['new']));
  await act(async () => finish(['old']));
  assert.deepEqual(view.result.current.items, ['new']);
});
test('hook aborts on change and unmount', async () => {
  const signals = [];
  const loader = () => async signal => { signals.push(signal); return []; };
  const view = start(loader());
  await act(async () => view.rerender({ load: loader() }));
  assert.deepEqual(signals.map(s => s.aborted), [true, false]);
  view.unmount();
  assert.equal(signals[1].aborted, true);
});
test('hook reports a failure', async () => {
  const view = start(async () => { throw new Error('offline'); });
  await waitFor(() => assert.equal(view.result.current.error?.message, 'offline'));
});
