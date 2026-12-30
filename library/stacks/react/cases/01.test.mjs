// library-expected: draft-follows-record
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import React from 'react';
import { App } from '../app.mjs';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { render, fireEvent, cleanup } = await import('@testing-library/react');
test('draft-follows-record', () => {
  const view = render(React.createElement(App, { id: 'A' }));
  fireEvent.change(view.getByLabelText('Draft'), { target: { value: 'Nháp A' } });
  view.rerender(React.createElement(App, { id: 'B' }));
  assert.equal(view.getByLabelText('Draft').value, '');
  cleanup();
});
