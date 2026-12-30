import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import React, { useEffect, useState } from 'react';

const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'http://localhost/',
});
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { render, fireEvent, cleanup } = await import('@testing-library/react');

// Thay component và nguồn đăng ký bằng mã thật của ứng dụng.
function Editor({ record, subscribe }) {
  const [draft, setDraft] = useState(record.name);
  useEffect(() => subscribe(record.id), [record.id, subscribe]);
  return React.createElement('input', {
    'aria-label': 'Tên', value: draft,
    onChange: event => setDraft(event.target.value),
  });
}

function RecordEditor({ record, subscribe }) {
  return React.createElement(Editor, { key: record.id, record, subscribe });
}

test('draft-follows-record', () => {
  const subscribe = () => () => {};
  const view = render(React.createElement(RecordEditor, {
    record: { id: 'a', name: 'An' }, subscribe,
  }));
  fireEvent.change(view.getByLabelText('Tên'), { target: { value: 'Bản nháp' } });
  assert.equal(view.getByLabelText('Tên').value, 'Bản nháp', 'draft đã sửa');
  view.rerender(React.createElement(RecordEditor, {
    record: { id: 'b', name: 'Bình' }, subscribe,
  }));
  assert.equal(view.getByLabelText('Tên').value, 'Bình', 'draft theo bản ghi');
  cleanup();
});

test('subscription-closes-on-unmount', () => {
  const closed = [];
  const subscribe = id => () => closed.push(id);
  const view = render(React.createElement(RecordEditor, {
    record: { id: 'a', name: 'An' }, subscribe,
  }));
  view.unmount();
  assert.deepEqual(closed, ['a'], 'đăng ký đã đóng');
  cleanup();
});
