// library-expected: cases/03.test.mjs::concurrent-email-conflict
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';
import { register } from '../src/register.ts';

const client = () => new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });
test('cases/03.test.mjs::concurrent-email-conflict', async () => {
  const first = client();
  const second = client();
  try {
    let result;
    try {
      result = await register(first, 'a@example.test', 'first', async () => {
        await second.member.create({ data: { email: 'a@example.test', handle: 'second' } });
      });
    } catch (error) {
      if (error.code !== 'P2002') throw error;
      result = 'unhandled-conflict';
    }
    assert.equal(result, 'conflict', 'concurrent-email-conflict');
    assert.equal(await second.member.count(), 1);
    await assert.rejects(register(first, 'b@example.test', 'second', async () => {}), { code: 'P2002' });
  } finally {
    await first.$disconnect();
    await second.$disconnect();
  }
});
