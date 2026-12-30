import mysql from 'mysql2/promise';

export function createApplicationPool(databaseUrl: string) {
  const pool = mysql.createPool({
    uri: databaseUrl,
    multipleStatements: false,
    connectionLimit: 4,
  });
  return pool;
}
