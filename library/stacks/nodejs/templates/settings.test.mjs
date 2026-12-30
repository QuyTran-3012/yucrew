// library-expected: settings-validation
import test from 'node:test';
import assert from 'node:assert/strict';
import { settings } from '../src/settings.mjs';
test('settings-validation', () => {
  assert.deepEqual(settings({ PORT: '42', DEBUG: 'false' }), { port: 42, debug: false });
  assert.equal(settings({}).port, 3000);
  for (const value of ['', '3x', '65536', 12]) {
    assert.throws(() => settings({ PORT: value }), e => e.message === 'Invalid PORT');
  }
  assert.throws(() => settings({ DEBUG: 'secret' }), e => e.message === 'Invalid DEBUG');
});
