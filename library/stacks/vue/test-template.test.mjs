import { test } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body></body></html>');
for (const key of ['window', 'document', 'Node', 'Element', 'HTMLElement', 'SVGElement']) {
  globalThis[key] = dom.window[key];
}
const { mount } = await import('@vue/test-utils');
const { defineComponent, h, onMounted, onUnmounted, nextTick } = await import('vue');

// Thay component minh họa bằng component thật của ứng dụng.
const Editor = defineComponent({
  props: { label: { type: String, required: true }, onActivity: { type: Function, required: true } },
  emits: ['save'],
  setup(props, { emit }) {
    const save = () => { props.onActivity(); emit('save', props.label); };
    onMounted(() => window.addEventListener('editor-save', save));
    onUnmounted(() => window.removeEventListener('editor-save', save));
    return () => h('p', props.label);
  },
});

test('prop-event-and-cleanup', async () => {
  let calls = 0;
  const wrapper = mount(Editor, { props: { label: 'An', onActivity: () => calls++ } });
  assert.equal(wrapper.text(), 'An', 'nhãn ban đầu');

  // Thay dữ liệu và sự kiện theo hợp đồng component.
  await wrapper.setProps({ label: 'Bình' });
  await nextTick();
  assert.equal(wrapper.text(), 'Bình', 'nhãn sau khi đổi prop');
  window.dispatchEvent(new window.Event('editor-save'));
  assert.deepEqual(wrapper.emitted('save'), [['Bình']], 'payload khi lưu');

  wrapper.unmount();
  window.dispatchEvent(new window.Event('editor-save'));
  assert.equal(calls, 1, 'listener đã được gỡ');
});
