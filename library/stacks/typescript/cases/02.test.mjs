// library-expected: save-validation
import assert from 'node:assert/strict';
import test from 'node:test';
import { save, isSaving } from '../example.mjs';

test('save-validation', () => {
  assert.throws(() => save(''), /invalid/);
  assert.equal(isSaving(), false);
  save('valid');
  assert.equal(isSaving(), false);
});
