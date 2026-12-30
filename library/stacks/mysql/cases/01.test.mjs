// library-expected: cases/01.test.mjs::last-seat-is-sold-once
import assert from 'node:assert/strict';
import { test } from 'node:test';
import mysql from 'mysql2/promise';
import { buySeats } from '../src/seats.mjs';

async function withConcert(remaining, run) {
  const pool = mysql.createPool({ uri: process.env.DATABASE_URL, connectionLimit: 2 });
  try {
    await pool.query('CREATE TABLE concerts (id INT PRIMARY KEY, remaining INT NOT NULL)');
    await pool.query('INSERT INTO concerts VALUES (1, ?)', [remaining]);
    await run(pool);
  } finally {
    await pool.query('DROP TABLE concerts');
    await pool.end();
  }
}

// Lượt đọc không khóa chỉ trả về khi cả hai người mua đã đọc xong.
function holdReadsUntilBothArrive(pool) {
  const { promise, resolve } = Promise.withResolvers();
  const getConnection = pool.getConnection.bind(pool);
  let readers = 0;
  pool.getConnection = async () => {
    const connection = await getConnection();
    const query = connection.query.bind(connection);
    connection.query = async (sql, ...values) => {
      const result = await query(sql, ...values);
      if (/^\s*SELECT/i.test(sql) && !/FOR UPDATE/i.test(sql)) {
        readers += 1;
        if (readers === 2) resolve();
        await promise;
      }
      return result;
    };
    return connection;
  };
}

test('cases/01.test.mjs::last-seat-is-sold-once', async () => {
  await withConcert(1, async (pool) => {
    holdReadsUntilBothArrive(pool);
    const sold = await Promise.all([buySeats(pool, 1, 1), buySeats(pool, 1, 1)]);
    assert.deepEqual(sold.sort(), [false, true]);
  });
});

test('seats go down by the number sold', async () => {
  await withConcert(5, async (pool) => {
    assert.equal(await buySeats(pool, 1, 3), true);
    assert.equal(await buySeats(pool, 1, 3), false);
    const [[concert]] = await pool.query('SELECT remaining FROM concerts WHERE id = 1');
    assert.equal(concert.remaining, 2);
  });
});
