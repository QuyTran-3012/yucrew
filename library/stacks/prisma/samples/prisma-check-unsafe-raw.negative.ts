// library-expected: no-restricted-properties
type Database = { $queryRawUnsafe<T>(sql: string): Promise<T> };
type Account = { id: number; email: string };

export async function findAccount(db: Database, email: string) {
  const sql = `SELECT id, email FROM "Account" WHERE email = '${email}'`;
  const accounts = await db.$queryRawUnsafe<Account[]>(sql);
  if (accounts.length === 0) {
    return null;
  }
  return accounts[0];
}
