// library-expected: cases/02.test.mjs::wrong-price-is-refused
import assert from 'node:assert/strict';
import { test } from 'node:test';
import mysql from 'mysql2/promise';
import { addProduct } from '../src/products.mjs';

async function withProducts(run) {
  const connection = await mysql.createConnection(process.env.DATABASE_URL);
  try {
    await connection.query(`CREATE TABLE products (
      id INT AUTO_INCREMENT PRIMARY KEY,
      sku VARCHAR(20) NOT NULL,
      barcode VARCHAR(20) NOT NULL,
      price INT NOT NULL,
      CONSTRAINT uq_products_sku UNIQUE (sku),
      CONSTRAINT uq_products_barcode UNIQUE (barcode)
    )`);
    const prices = async () => {
      const [rows] = await connection.query('SELECT price FROM products ORDER BY id');
      return rows.map((row) => row.price);
    };
    await run(connection, prices);
  } finally {
    await connection.query('DROP TABLE products');
    await connection.end();
  }
}

test('cases/02.test.mjs::wrong-price-is-refused', async () => {
  await withProducts(async (connection, prices) => {
    const product = { sku: 'TEA-1', barcode: '8930001', price: 'liên hệ' };
    const outcome = await addProduct(connection, product).catch((error) => error.errno);
    assert.deepEqual([outcome, await prices()], [1366, []]);
  });
});

test('a known sku is reported and keeps its price', async () => {
  await withProducts(async (connection, prices) => {
    assert.equal(await addProduct(connection, { sku: 'TEA-1', barcode: '1', price: 30 }), 'added');
    assert.equal(await addProduct(connection, { sku: 'TEA-1', barcode: '2', price: 45 }), 'exists');
    assert.deepEqual(await prices(), [30]);
  });
});
