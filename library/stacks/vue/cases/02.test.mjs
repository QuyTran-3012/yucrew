// library-expected: new-row-target
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
const dom = new JSDOM('<!doctype html><html><body></body></html>');
for (const key of ['window', 'document', 'Node', 'Element', 'HTMLElement', 'SVGElement']) globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { nextTick, reactive } = await import('vue');
const { default: Component } = await import('../Component.vue');
test('new-row-target', async () => {
  const targets = [];
  const wrapper = mount(Component, { props: { scrollTo: (text) => targets.push(text) } });
  await wrapper.get('button').trigger('click');
  await nextTick();
  assert.deepEqual(targets, ['A2']);
  wrapper.unmount();
});
