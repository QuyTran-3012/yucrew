import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createElement as h } from 'react';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
for (const key of ['document', 'FormData', 'HTMLElement', 'Node']) globalThis[key] = dom.window[key];
const { render, screen, fireEvent, waitFor, act, cleanup } = await import('@testing-library/react');
const { {{name}}Form } = await import('../src/{{file}}-form.tsx');
afterEach(cleanup);

const field = () => screen.getByLabelText('Title');
const send = title => {
  fireEvent.change(field(), { target: { value: title } });
  fireEvent.submit(screen.getByRole('form', { name: 'Save item' }));
};

test('form refuses an empty title', async () => {
  let calls = 0;
  render(h({{name}}Form, { save: async () => { calls += 1; } }));
  send('  ');
  await waitFor(() => assert.equal(screen.getByRole('alert').textContent, 'Enter a title'));
  assert.equal(calls, 0);
  assert.equal(field().getAttribute('aria-describedby'), screen.getByRole('alert').id);
});
test('form locks the button while saving', async () => {
  let finish;
  const saved = [];
  render(h({{name}}Form, { save: title => { saved.push(title); return new Promise(resolve => { finish = resolve; }); } }));
  send(' Hello ');
  await waitFor(() => assert.equal(screen.getByRole('button', { name: 'Saving' }).disabled, true));
  assert.deepEqual(saved, ['Hello']);
  await act(async () => finish());
  assert.equal(screen.getByRole('button', { name: 'Save' }).disabled, false);
});
test('form keeps the input after a failure', async () => {
  render(h({{name}}Form, { save: async () => { throw new Error('offline'); } }));
  send('Hello');
  await waitFor(() => assert.equal(screen.getByRole('alert').textContent, 'Save failed'));
  assert.equal(field().value, 'Hello');
});
