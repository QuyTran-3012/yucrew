// library-expected: cases/03.test.mjs::refused-closing-changes-no-order
import assert from 'node:assert/strict';
import { test } from 'node:test';
import mysql from 'mysql2/promise';
import { closeMonth } from '../src/month.mjs';

async function withOrders(run) {
  const connection = await mysql.createConnection(process.env.DATABASE_URL);
  try {
    await connection.query(`CREATE TABLE orders (
      id INT PRIMARY KEY, month CHAR(7) NOT NULL, status VARCHAR(10) NOT NULL
    )`);
    await connection.query('CREATE TABLE closed_months (month CHAR(7) PRIMARY KEY)');
    await connection.query("INSERT INTO orders VALUES (1, '2026-11', 'open')");
    const statuses = async () => {
      const [rows] = await connection.query('SELECT status FROM orders ORDER BY id');
      return rows.map((row) => row.status);
    };
    await run(connection, statuses);
  } finally {
    await connection.query('DROP TABLE IF EXISTS orders, closed_months, archived_orders');
    await connection.end();
  }
}

test('cases/03.test.mjs::refused-closing-changes-no-order', async () => {
  await withOrders(async (connection, statuses) => {
    await closeMonth(connection, '2026-11');
    await connection.query("INSERT INTO orders VALUES (2, '2026-11', 'open')");
    await assert.rejects(closeMonth(connection, '2026-11'), { errno: 1062 });
    assert.deepEqual(await statuses(), ['closed', 'open']);
  });
});

test('closing a month archives its orders', async () => {
  await withOrders(async (connection, statuses) => {
    await closeMonth(connection, '2026-11');
    assert.deepEqual(await statuses(), ['closed']);
    const [archived] = await connection.query('SELECT id, status FROM archived_orders');
    assert.deepEqual(archived, [{ id: 1, status: 'closed' }]);
  });
});
