// library-expected: watch-stops
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
const dom = new JSDOM('<!doctype html><html><body></body></html>');
for (const key of ['window', 'document', 'Node', 'Element', 'HTMLElement', 'SVGElement']) globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { nextTick, reactive } = await import('vue');
const { default: Component } = await import('../Component.vue');
test('watch-stops', async () => {
  const signal = reactive({ value: 0 });
  const seen = [];
  const wrapper = mount(Component, { props: { signal, record: (value) => seen.push(value) } });
  await Promise.resolve();
  signal.value++;
  await nextTick();
  assert.deepEqual(seen, [1]);
  wrapper.unmount();
  signal.value++;
  await nextTick();
  assert.deepEqual(seen, [1]);
});
