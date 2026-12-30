// library-expected: fee-updates
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
const dom = new JSDOM('<!doctype html><html><body></body></html>');
for (const key of ['window', 'document', 'Node', 'Element', 'HTMLElement', 'SVGElement']) globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { nextTick, reactive } = await import('vue');
const { default: Component } = await import('../Component.vue');
test('fee-updates', async () => {
  const wrapper = mount(Component);
  assert.equal(wrapper.get('[data-total]').text(), '12');
  await wrapper.get('button').trigger('click');
  await nextTick();
  assert.equal(wrapper.get('[data-total]').text(), '17');
  wrapper.unmount();
});
