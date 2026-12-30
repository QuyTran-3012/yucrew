type Database = { $queryRaw<T>(strings: TemplateStringsArray, ...values: unknown[]): Promise<T> };
type Account = { id: number; email: string };

export async function listAccounts(db: Database, sort: string) {
  if (sort === 'email') {
    return db.$queryRaw<Account[]>`SELECT id, email FROM "Account" ORDER BY email`;
  }
  if (sort === 'id') {
    return db.$queryRaw<Account[]>`SELECT id, email FROM "Account" ORDER BY id`;
  }
  throw new Error('Unsupported sort column');
}
