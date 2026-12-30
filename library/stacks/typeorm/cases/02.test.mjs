// library-expected: cases/02.test.mjs::query-count-stays-constant
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { open, listAccounts } from '../src/accounts.ts';

test('cases/02.test.mjs::query-count-stays-constant', async () => {
  let queries = 0;
  const logger = {
    logQuery(query) { if (/^SELECT/i.test(query)) queries++; },
    logQueryError() {}, logQuerySlow() {}, logSchemaBuild() {}, logMigration() {}, log() {},
  };
  const source = await open(logger);
  try {
    queries = 0;
    const first = await listAccounts(source, 3);
    const three = queries;
    queries = 0;
    const second = await listAccounts(source, 6);
    const six = queries;
    assert.equal(first.length, 3);
    assert.equal(second.length, 6);
    assert.ok(second.every((account) => account.entries.length === 1));
    assert.equal(six, three, 'query-count-stays-constant');
  } finally {
    await source.destroy();
  }
});
