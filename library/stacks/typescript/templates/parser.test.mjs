import assert from 'node:assert/strict';
import test from 'node:test';
import { parse, InputError } from '../src/{{name}}-parser.ts';

test('parser accepts valid data', () => {
  assert.deepEqual(parse({ name: 'Ada' }), { name: 'Ada' });
});
test('parser refuses inherited and extra fields', () => {
  assert.throws(() => parse(Object.create({ name: 'Ada' })), InputError);
  assert.throws(() => parse({ name: 'Ada', extra: true }), InputError);
});
test('parser reports closed error code', () => {
  assert.throws(() => parse(null), { code: 'invalid_input' });
});
