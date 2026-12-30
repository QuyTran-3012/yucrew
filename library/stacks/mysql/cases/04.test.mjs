// library-expected: cases/04.test.mjs::refused-order-is-never-saved
import assert from 'node:assert/strict';
import { test } from 'node:test';
import mysql from 'mysql2/promise';
import { placeOrder } from '../src/orders.mjs';

test('cases/04.test.mjs::refused-order-is-never-saved', async () => {
  const pool = mysql.createPool({ uri: process.env.DATABASE_URL, connectionLimit: 1 });
  const reader = await mysql.createConnection(process.env.DATABASE_URL);
  try {
    await reader.query('CREATE TABLE orders (id VARCHAR(10) PRIMARY KEY)');
    await reader.query(`CREATE TABLE order_lines (
      order_id VARCHAR(10) NOT NULL,
      sku VARCHAR(20) NOT NULL,
      quantity INT NOT NULL,
      CONSTRAINT ck_order_lines_quantity CHECK (quantity > 0)
    )`);
    const wrong = { id: 'A-1', lines: [{ sku: 'TEA-1', quantity: 0 }] };
    await assert.rejects(placeOrder(pool, wrong), /ck_order_lines_quantity/);
    await placeOrder(pool, { id: 'A-2', lines: [{ sku: 'TEA-1', quantity: 2 }] });
    const [orders] = await reader.query('SELECT id FROM orders ORDER BY id');
    assert.deepEqual(orders, [{ id: 'A-2' }]);
  } finally {
    await pool.end();
    await reader.end();
  }
});
