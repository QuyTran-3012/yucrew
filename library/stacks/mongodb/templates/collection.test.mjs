// library-expected: templates/collection.test.mjs::only-the-same-email-exists
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MongoClient } from 'mongodb';
import { addUser, prepareUsers } from '../src/db/users.ts';

async function withUsers(run) {
  const client = await new MongoClient(process.env.DATABASE_URL).connect();
  try {
    await prepareUsers(client.db());
    await run(client.db());
  } finally {
    await client.db().dropCollection('users');
    await client.close();
  }
}

test('templates/collection.test.mjs::only-the-same-email-exists', async () => {
  await withUsers(async (db) => {
    await db.collection('users').createIndex({ name: 1 }, { unique: true });
    assert.equal(await addUser(db, { email: 'lan@example.test', name: 'Lan' }), 'added');
    assert.equal(await addUser(db, { email: 'lan@example.test', name: 'Mai' }), 'exists');
    const sameName = addUser(db, { email: 'mai@example.test', name: 'Lan' });
    const outcome = await sameName.catch((error) => error.keyPattern);
    assert.deepEqual(outcome, { name: 1 });
  });
});

test('the server refuses a wrong document of any writer', async () => {
  await withUsers(async (db) => {
    const write = db.collection('users').insertOne({ email: 3, name: 'Lan' });
    await assert.rejects(write, { code: 121 });
  });
});

test('an older collection gets the rules and keeps its users', async () => {
  await withUsers(async (db) => {
    await addUser(db, { email: 'lan@example.test', name: 'Lan' });
    await db.command({ collMod: 'users', validator: {} });
    await prepareUsers(db);
    await assert.rejects(db.collection('users').insertOne({ email: 3 }), { code: 121 });
    assert.equal(await db.collection('users').countDocuments(), 1);
  });
});
