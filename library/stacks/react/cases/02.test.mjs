// library-expected: clock-advances
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import React from 'react';
import { App } from '../app.mjs';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { render, cleanup, act } = await import('@testing-library/react');
test('clock-advances', t => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const clear = t.mock.method(globalThis, 'clearInterval');
  const view = render(React.createElement(App));
  for (let i = 0; i < 3; i++) act(() => t.mock.timers.tick(1000));
  assert.equal(view.container.querySelector('output').textContent, '3');
  view.unmount();
  assert.equal(clear.mock.callCount(), 1);
  cleanup();
});
