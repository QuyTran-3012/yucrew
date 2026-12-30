import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createElement as h } from 'react';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
for (const key of ['document', 'FormData', 'HTMLElement', 'Node']) globalThis[key] = dom.window[key];
const { render, screen, cleanup } = await import('@testing-library/react');
const { {{name}} } = await import('../src/{{file}}.tsx');
afterEach(cleanup);

const show = state => h({{name}}, { state });

test('component shows each state', () => {
  const view = render(show({ status: 'loading' }));
  assert.equal(screen.getByRole('status').textContent, 'Loading');
  view.rerender(show({ status: 'empty' }));
  assert.ok(screen.getByText('No data'));
  view.rerender(show({ status: 'error', message: 'Failed' }));
  assert.equal(screen.getByRole('alert').textContent, 'Failed');
});
test('component renders data as text', () => {
  const view = render(show({ status: 'data', items: [{ id: '1', title: '<b>text</b>' }] }));
  assert.equal(screen.getByRole('list', { name: 'Items' }).textContent, '<b>text</b>');
  assert.equal(view.container.querySelector('b'), null);
});
