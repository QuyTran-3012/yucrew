// library-expected: help-does-not-submit
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import React from 'react';
import { App } from '../app.mjs';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { render, fireEvent, cleanup } = await import('@testing-library/react');
test('help-does-not-submit', () => {
  let submits = 0;
  const onSubmit = event => { event.preventDefault(); submits++; };
  const view = render(React.createElement(App, { onSubmit }));
  fireEvent.click(view.getByText('Trợ giúp'));
  assert.equal(submits, 0);
  assert.ok(view.getByText('Nhập mã trước khi lưu.'));
  fireEvent.click(view.getByText('Lưu'));
  assert.equal(submits, 1);
  cleanup();
});
