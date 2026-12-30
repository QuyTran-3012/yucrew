// library-expected: completion-keeps-loop-alive
import test from 'node:test';
import assert from 'node:assert/strict';
import { scheduleCompletion } from '../sample.mjs';

test('completion-keeps-loop-alive', () => {
  const messages = [];
  const timer = scheduleCompletion(fn => setTimeout(fn, 60000), text => messages.push(text));
  try {
    assert.equal(timer.hasRef(), true);
  } finally {
    clearTimeout(timer);
  }
});
