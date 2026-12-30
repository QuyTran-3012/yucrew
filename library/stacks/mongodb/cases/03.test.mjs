// library-expected: cases/03.test.mjs::unknown-filter-is-refused
import { test } from 'node:test';
import assert from 'node:assert/strict';
import mongoose from 'mongoose';
import { removeByFilter } from '../users.mjs';

test('cases/03.test.mjs::unknown-filter-is-refused', async () => {
  const connection = await mongoose.createConnection(process.env.DATABASE_URL).asPromise();
  try {
    const user = connection.model('User', new mongoose.Schema({ email: String }));
    await user.createCollection();
    await user.create([{ email: 'one@example.invalid' }, { email: 'two@example.invalid' }]);
    let error;
    try {
      await removeByFilter(user, { emali: 'one@example.invalid' });
    } catch (caught) {
      error = caught;
    }
    assert.equal(error?.name, 'StrictModeError');
    assert.equal(await user.countDocuments(), 2);
  } finally {
    await connection.close();
  }
});
