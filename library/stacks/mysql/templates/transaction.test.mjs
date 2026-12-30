// library-expected: templates/transaction.test.mjs::deadlock-runs-the-work-again
import assert from 'node:assert/strict';
import { test } from 'node:test';
import mysql from 'mysql2/promise';
import { runTransaction } from '../src/db/transaction.ts';

async function withItems(connectionLimit, run) {
  const pool = mysql.createPool({ uri: process.env.DATABASE_URL, connectionLimit });
  try {
    await pool.query('CREATE TABLE items (id INT PRIMARY KEY, quantity INT NOT NULL)');
    await pool.query('INSERT INTO items VALUES (1, 0), (2, 0), (3, 0), (4, 0), (5, 0)');
    const quantities = async () => {
      const [rows] = await pool.query('SELECT quantity FROM items WHERE id <= 2 ORDER BY id');
      return rows.map((row) => row.quantity);
    };
    await run(pool, quantities);
  } finally {
    await pool.query('DROP TABLE items');
    await pool.end();
  }
}

const add = (connection, id) =>
  connection.execute('UPDATE items SET quantity = quantity + 1 WHERE id = ?', [id]);

test('templates/transaction.test.mjs::deadlock-runs-the-work-again', async () => {
  await withItems(2, async (pool, quantities) => {
    // Bên kia đã sửa nhiều dòng hơn nên InnoDB chọn hủy transaction của `runTransaction`.
    const other = await pool.getConnection();
    await other.beginTransaction();
    await other.query('UPDATE items SET quantity = quantity + 1 WHERE id >= 2');
    const { promise: firstRowLocked, resolve } = Promise.withResolvers();
    let attempts = 0;
    const work = runTransaction(pool, async (connection) => {
      attempts += 1;
      await add(connection, 1);
      resolve();
      await add(connection, 2);
    });
    await firstRowLocked;
    await add(other, 1);
    await other.commit();
    other.release();
    await work;
    assert.deepEqual([attempts, await quantities()], [2, [2, 2]]);
  });
});

test('a refused statement undoes the ones before it and is not repeated', async () => {
  await withItems(1, async (pool, quantities) => {
    let attempts = 0;
    const work = runTransaction(pool, async (connection) => {
      attempts += 1;
      await add(connection, 1);
      await connection.query('INSERT INTO items VALUES (2, 9)');
    });
    await assert.rejects(work, { errno: 1062 });
    assert.deepEqual([attempts, await quantities()], [1, [0, 0]]);
  });
});

test('a connection that cannot roll back is not used again', async () => {
  await withItems(1, async (pool, quantities) => {
    const faulty = {
      async getConnection() {
        const connection = await pool.getConnection();
        connection.rollback = async () => {
          throw new Error('rollback timed out');
        };
        return connection;
      },
    };
    const work = runTransaction(faulty, async (connection) => {
      await add(connection, 1);
      await connection.query('INSERT INTO items VALUES (2, 9)');
    });
    await assert.rejects(work, { errno: 1062 });
    assert.deepEqual(await quantities(), [0, 0]);
  });
});
