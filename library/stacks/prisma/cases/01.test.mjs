// library-expected: cases/01.test.mjs::transfer-rolls-back
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';
import { transfer } from '../src/transfer.ts';

const client = () => new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });
test('cases/01.test.mjs::transfer-rolls-back', async () => {
  const writer = client();
  const reader = client();
  try {
    await assert.rejects(transfer(writer, 1, 999, 5), { code: 'P2025' });
    const account = await reader.account.findUniqueOrThrow({ where: { id: 1 } });
    assert.equal(account.balance, 20, 'transfer-rolls-back');
  } finally {
    await writer.$disconnect();
    await reader.$disconnect();
  }
});
