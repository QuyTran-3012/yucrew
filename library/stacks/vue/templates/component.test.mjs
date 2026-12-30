import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
const dom = new JSDOM('<!doctype html>');
for (const key of ['window','document','Node','Element','HTMLElement','SVGElement']) globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { default: Component } = await import('../src/features/{{name}}/{{name}}-list.vue');
test('states-are-accessible', async () => {
  const w = mount(Component, { props: { state: { kind: 'loading' } } });
  assert.equal(w.get('[role=status]').text(), 'Loading');
  await w.setProps({ state: { kind: 'empty' } });
  assert.match(w.text(), /No data/);
  await w.setProps({ state: { kind: 'error', message: 'Failed' } });
  assert.equal(w.get('[role=alert]').text(), 'Failed');
  await w.setProps({ state: { kind: 'data', items: [{ id: '1', name: 'One' }] } });
  assert.equal(w.get('ul[aria-label]').text(), 'One');
  w.unmount();
});
