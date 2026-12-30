// library-expected: utf8-across-chunks
import test from 'node:test';
import assert from 'node:assert/strict';
import { readText } from '../sample.mjs';

test('utf8-across-chunks', () => {
  const value = 'café 🍀';
  const bytes = Buffer.from(value);
  for (let i = 1; i < bytes.length; i++) {
    assert.equal(readText([bytes.subarray(0, i), bytes.subarray(i)]), value);
  }
});
