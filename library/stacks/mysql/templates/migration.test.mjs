// library-expected: templates/migration.test.mjs::required-column
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import mysql from 'mysql2/promise';

test('templates/migration.test.mjs::required-column', async () => {
  const pool = mysql.createPool(process.env.DATABASE_URL);
  try {
    await pool.query('CREATE TABLE customers (id INT PRIMARY KEY) ENGINE=InnoDB');
    await pool.query('INSERT INTO customers VALUES (1), (2)');
    const sql = await readFile(new URL('../db/migrations/0002-customer-region.sql', import.meta.url), 'utf8');
    const steps = sql.split(';').map((step) => step.trim()).filter(Boolean);
    assert.equal(steps.length, 3);
    await pool.query(steps[0]);
    const [columns] = await pool.query("SHOW COLUMNS FROM customers LIKE 'region'");
    assert.equal(columns[0].Null, 'YES');
    await pool.query(steps[1]);
    const [rows] = await pool.query('SELECT region FROM customers ORDER BY id');
    assert.deepEqual(rows.map(({ region }) => region), ['unknown', 'unknown']);
    await pool.query(steps[2]);
    const [required] = await pool.query("SHOW COLUMNS FROM customers LIKE 'region'");
    assert.equal(required[0].Null, 'NO');
    await assert.rejects(pool.query('INSERT INTO customers (id, region) VALUES (3, NULL)'), { errno: 1048 });
  } finally {
    await pool.end();
  }
});
