import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
const dom = new JSDOM('<!doctype html>');
for (const key of ['window','document','Node','Element','HTMLElement','SVGElement']) globalThis[key] = dom.window[key];
const { mount } = await import('@vue/test-utils');
const { default: Form } = await import('../src/features/{{name}}/{{name}}-form.vue');
test('draft-validation-and-single-submit', async () => {
  let done; const saved = { name: 'Original' }; let calls = 0;
  const w = mount(Form, { props: { saved, save: () => { calls++; return new Promise(r => done = r); } } });
  await w.get('input').setValue(''); await w.get('form').trigger('submit');
  assert.equal(w.get('input').attributes('aria-describedby'), w.get('[role=alert]').attributes('id'));
  assert.equal(calls, 0);
  await w.get('input').setValue('Changed');
  assert.equal(saved.name, 'Original');
  await w.get('form').trigger('submit'); await w.get('form').trigger('submit');
  assert.equal(calls, 1, 'single-submit');
  done(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(w.emitted('saved')[0], [{ name: 'Changed' }]);
  w.unmount();
});

test('save-failure-remains-visible', async () => {
  const w = mount(Form, { props: { saved: { name: 'One' }, save: async () => { throw new Error('failed'); } } });
  await w.get('form').trigger('submit');
  await Promise.resolve();
  assert.match(w.get('[role=alert]').text(), /Unable to save/);
  assert.equal(w.emitted('saved'), undefined);
  assert.equal(w.emitted('failed')[0][0].message, 'failed', 'keeps-cause');
  w.unmount();
});

test('two-forms-have-their-own-error-id', async () => {
  const { h } = await import('vue');
  const props = { saved: { name: '' }, save: async () => {} };
  const w = mount({ render: () => [h(Form, props), h(Form, props)] });
  for (const form of w.findAll('form')) await form.trigger('submit');
  const [first, second] = w.findAll('[role=alert]').map((node) => node.attributes('id'));
  assert.ok(first && second && first !== second, 'unique-error-id');
  w.unmount();
});
