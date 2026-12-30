import mysql from 'mysql2/promise';

const steps = [
  'ALTER TABLE account ADD COLUMN status VARCHAR(20) NULL',
  "UPDATE account SET status = 'active' WHERE status IS NULL",
  'ALTER TABLE account MODIFY status VARCHAR(20) NOT NULL',
];

// Migration có nhiều câu nhưng gửi từng câu, nên không cần bật đa câu lệnh.
export async function addAccountStatus(connection: mysql.Connection) {
  for (const [index, statement] of steps.entries()) {
    await connection.query(statement);
    console.info(`Đã xong bước ${index + 1}/${steps.length}`);
  }
}
