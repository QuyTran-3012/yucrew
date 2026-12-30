import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { createElement as h } from 'react';

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
globalThis.window = dom.window;
for (const key of ['document', 'FormData', 'HTMLElement', 'Node']) globalThis[key] = dom.window[key];
const { renderHook, cleanup } = await import('@testing-library/react');
const { {{name}}Provider, use{{name}} } = await import('../src/{{file}}-context.tsx');
afterEach(cleanup);

test('context gives the value of the provider', () => {
  const wrapper = ({ children }) => h({{name}}Provider, { value: 'ready' }, children);
  assert.equal(renderHook(() => use{{name}}(), { wrapper }).result.current, 'ready');
});
test('context refuses use outside of the provider', () => {
  assert.throws(() => renderHook(() => use{{name}}()), { message: 'PROVIDER_REQUIRED' });
});
