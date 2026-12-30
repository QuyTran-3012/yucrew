// library-expected: templates/migration.test.mjs::migration-preserves-rows
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { rename } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';

const deploy = () => spawnSync(process.execPath, ['node_modules/prisma/build/index.js', 'migrate', 'deploy'], { stdio: 'ignore', env: process.env });
test('templates/migration.test.mjs::migration-preserves-rows', async () => {
  const db = new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });
  const later = 'prisma/migrations/202612280002_display_name';
  const staged = 'prisma/staged-display-name';
  let moved = false;
  try {
    await rename(later, staged);
    moved = true;
    assert.equal(deploy().status, 0, 'initial migration');
    await db.$executeRaw`INSERT INTO "Member" (id, email) VALUES (1, 'one@example.test'), (2, 'two@example.test')`;
    await rename(staged, later);
    moved = false;
    const applied = deploy();
    if (applied.error) throw applied.error;
    const columns = await db.$queryRaw`SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'Member' AND column_name = 'displayName'`;
    const rows = columns.length
      ? await db.$queryRaw`SELECT id, email, "displayName" FROM "Member" ORDER BY id`
      : await db.$queryRaw`SELECT id, email, NULL::text AS "displayName" FROM "Member" ORDER BY id`;
    assert.deepEqual(rows.map(({ id, email }) => ({ id, email })), [
      { id: 1, email: 'one@example.test' },
      { id: 2, email: 'two@example.test' },
    ]);
    assert.ok(rows.every((row) => typeof row.displayName === 'string' && row.displayName.length > 0), 'migration-preserves-rows');
    assert.deepEqual(rows.map(({ email, displayName }) => displayName === email), [true, true]);
    assert.equal(applied.status, 0);
    await assert.rejects(db.$executeRaw`INSERT INTO "Member" (id, email, "displayName") VALUES (3, 'three@example.test', NULL)`);

  } finally {
    if (moved) await rename(staged, later);
    await db.$disconnect();
  }
});
