// library-expected: page-size-config
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildPage } from '../example.mjs';

test('page-size-config', () => {
  assert.equal(buildPage({ pageSize: 50 }).size, 50);
  assert.equal(buildPage({}).size, 25);
});
