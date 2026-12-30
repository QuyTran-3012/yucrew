// library-expected: notification-patch
import assert from 'node:assert/strict';
import test from 'node:test';
import { update } from '../example.mjs';

test('notification-patch', () => {
  assert.equal(update({ notify: true }, { notify: false }).notify, false);
  assert.equal(update({ notify: false }, { notify: true }).notify, true);
  assert.equal(update({ notify: true }, {}).notify, true);
});
