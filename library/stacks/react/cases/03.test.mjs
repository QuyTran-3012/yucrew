// library-expected: feed-closes
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import React from 'react';
import { App } from '../app.mjs';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { render, cleanup } = await import('@testing-library/react');
test('feed-closes', () => {
  let active = 0;
  const openFeed = () => { active++; return () => { active--; }; };
  const view = render(React.createElement(React.StrictMode, null, React.createElement(App, { openFeed })));
  assert.equal(active, 1);
  view.unmount();
  assert.equal(active, 0);
  cleanup();
});
