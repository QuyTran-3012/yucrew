// library-expected: templates/data-source.test.mjs::data-source-options
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { dataSource, databaseOptions } from '../src/database/data-source.ts';

test('templates/data-source.test.mjs::data-source-options', async () => {
  assert.throws(() => databaseOptions({}), /DATABASE_URL_REQUIRED/);
  const options = databaseOptions({ DATABASE_URL: process.env.DATABASE_URL });
  assert.equal(options.synchronize, false);
  assert.equal(options.extra.max, 2);
  try {
    await dataSource.initialize();
    assert.equal((await dataSource.query('SELECT 1 AS value'))[0].value, 1);
    assert.equal(dataSource.options.url, process.env.DATABASE_URL);
    assert.deepEqual(await dataSource.query('SHOW statement_timeout'), [{ statement_timeout: '5s' }]);
    assert.deepEqual(await dataSource.query('SHOW lock_timeout'), [{ lock_timeout: '1s' }]);
  } finally {
    if (dataSource.isInitialized) await dataSource.destroy();
  }
});
