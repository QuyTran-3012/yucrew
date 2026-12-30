type Database = { $queryRaw<T>(strings: TemplateStringsArray, ...values: unknown[]): Promise<T> };
type Account = { id: number; email: string };

export async function findAccount(db: Database, email: string) {
  const accounts = await db.$queryRaw<Account[]>`
    SELECT id, email FROM "Account" WHERE email = ${email}
  `;
  if (accounts.length === 0) {
    return null;
  }
  return accounts[0];
}
