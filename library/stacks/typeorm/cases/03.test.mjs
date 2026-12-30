// library-expected: cases/03.test.mjs::concurrent-create-is-conflict
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { open, createMember } from '../src/members.ts';

test('cases/03.test.mjs::concurrent-create-is-conflict', async () => {
  const writer = await open();
  const competitor = await open();
  try {
    const result = await createMember(writer, 'lan', async () => {
      await competitor.query('INSERT INTO members (name, email) VALUES ($1, $2)', ['lan', 'other']);
    }).catch((error) => error.driverError?.code);
    assert.equal(result, 'exists', 'concurrent-create-is-conflict');
    assert.equal((await competitor.query('SELECT id FROM members WHERE name = $1', ['lan'])).length, 1);
    await assert.rejects(createMember(writer, 'mai', async () => {
      await competitor.query('INSERT INTO members (name, email) VALUES ($1, $2)', ['other', 'mai']);
    }), (error) => error.driverError?.code === '23505' && error.driverError?.constraint === 'members_email_key');
  } finally {
    await competitor.destroy();
    await writer.destroy();
  }
});
