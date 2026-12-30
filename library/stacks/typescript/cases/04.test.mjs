// library-expected: review-status
import assert from 'node:assert/strict';
import test from 'node:test';
import { badge } from '../example.ts';

test('review-status', () => {
  assert.equal(badge({ kind: 'review' }), 'Needs review');
  assert.equal(badge({ kind: 'done' }), 'Completed');
  assert.equal(badge({ kind: 'running' }), 'Running');
});
