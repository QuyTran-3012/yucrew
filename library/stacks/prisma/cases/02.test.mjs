// library-expected: cases/02.test.mjs::bounded-queries
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';
import { listAuthors } from '../src/authors.ts';

test('cases/02.test.mjs::bounded-queries', async () => {
  const db = new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }), log: [{ emit: 'event', level: 'query' }] });
  let queries = 0;
  db.$on('query', () => { queries += 1; });
  try {
    await listAuthors(db, 3);
    queries = 0;
    const three = await listAuthors(db, 3);
    const firstCount = queries;
    queries = 0;
    const six = await listAuthors(db, 6);
    assert.equal(three.length, 3);
    assert.equal(six.length, 6);
    assert.equal(six[0].posts.length, 1);
    assert.equal(six[1].posts.length, 0);
    assert.equal(queries, firstCount, 'bounded-queries');
  } finally { await db.$disconnect(); }
});
