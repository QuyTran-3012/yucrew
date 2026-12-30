// library-expected: cases/01.test.mjs::rollback-removes-entry
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { open, record } from '../src/entry.ts';

test('cases/01.test.mjs::rollback-removes-entry', async () => {
  const writer = await open();
  const reader = await open();
  try {
    await assert.rejects(record(writer), /cancelled/);
    const rows = await reader.query('SELECT id FROM entries');
    assert.equal(rows.length, 0, 'rollback-removes-entry');
  } finally {
    await reader.destroy();
    await writer.destroy();
  }
});
