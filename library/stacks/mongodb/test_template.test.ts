import assert from 'node:assert/strict';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import { MongoClient, type Collection } from 'mongodb';

type Member = { email: string };

const client = new MongoClient(process.env.DATABASE_URL!);
let members: Collection<Member>;

before(() => client.connect());
beforeEach(async () => {
  // Thay bằng collection và index của dự án.
  members = client.db().collection<Member>('members_test');
  await members.createIndex({ email: 1 }, { unique: true });
});
afterEach(() => members.drop());
after(() => client.close());

test('lưu thành viên', async () => {
  await members.insertOne({ email: 'lan@example.test' });
  assert.equal(await members.countDocuments({ email: 'lan@example.test' }), 1);
});

test('từ chối email trùng, không còn dữ liệu của test trước', async () => {
  assert.equal(await members.countDocuments(), 0);
  await members.insertOne({ email: 'lan@example.test' });
  await assert.rejects(members.insertOne({ email: 'lan@example.test' }), {
    code: 11000,
    keyPattern: { email: 1 },
  });
});
