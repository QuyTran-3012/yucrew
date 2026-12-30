import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { PrismaPg } from '@prisma/adapter-pg';
import { PrismaClient } from './src/generated/prisma/client.ts';

// Thay User và email theo schema ứng dụng.
const client = () => new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL! }) });

test('lưu và đọc', async () => {
  const db = client(), email = randomUUID();
  try {
    const created = await db.user.create({ data: { email } });
    assert.deepEqual(await db.user.findUnique({ where: { email } }), created);
  } finally {
    try { await db.user.deleteMany({ where: { email } }); }
    finally { await db.$disconnect(); }
  }
});

test('từ chối khóa trùng', async () => {
  const db = client(), email = randomUUID();
  try {
    const original = await db.user.create({ data: { email } });
    await assert.rejects(db.user.create({ data: { email } }), (error: unknown) =>
      typeof error === 'object' && error !== null && 'code' in error && error.code === 'P2002');
    assert.deepEqual(await db.user.findMany({ where: { email } }), [original]);
  } finally {
    try { await db.user.deleteMany({ where: { email } }); }
    finally { await db.$disconnect(); }
  }
});
