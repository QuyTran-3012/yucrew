import assert from 'node:assert/strict';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import mysql from 'mysql2/promise';

let pool: mysql.Pool;
let connection: mysql.PoolConnection;

before(() => {
  pool = mysql.createPool(process.env.DATABASE_URL!);
});
beforeEach(async () => {
  connection = await pool.getConnection();
  await connection.beginTransaction();
});
afterEach(async () => {
  await connection.rollback();
  connection.release();
});
after(() => pool.end());

// Thay bằng hàm và bảng của dự án.
const addMember = (name: string) =>
  connection.execute('INSERT INTO members (name) VALUES (?)', [name]);

async function memberNames() {
  const [rows] = await connection.query<mysql.RowDataPacket[]>('SELECT name FROM members');
  return rows.map((row) => row.name);
}

test('lưu thành viên', async () => {
  await addMember('Lan');
  assert.deepEqual(await memberNames(), ['Lan']);
});

test('từ chối tên trùng, không còn dữ liệu của test trước', async () => {
  assert.deepEqual(await memberNames(), []);
  await addMember('Lan');
  await assert.rejects(addMember('Lan'), { errno: 1062, message: /uq_members_name/ });
});
