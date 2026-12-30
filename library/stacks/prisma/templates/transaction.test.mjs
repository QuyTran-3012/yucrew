// library-expected: templates/transaction.test.mjs::serializable-retry
import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { fileURLToPath } from 'node:url';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';
import { withSerializableRetry } from '../src/db/transaction.ts';

const client = () =>
  new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });
const addOne = {
  model: (db) => db.counter.update({ where: { id: 1 }, data: { value: { increment: 1 } } }),
  raw: (db) => db.$executeRaw`UPDATE counter SET value = value + 1 WHERE id = 1`,
};

test('templates/transaction.test.mjs::serializable-retry', async () => {
  const db = client();
  const other = client();
  const value = async () => (await db.counter.findUnique({ where: { id: 1 } })).value;

  // Người khác ghi chen giữa lúc đọc và lúc ghi, trong `conflicts` lượt đầu.
  const run = async (write, conflicts) => {
    const start = await value();
    let calls = 0;
    const outcome = await withSerializableRetry(db, async (tx) => {
      calls += 1;
      await tx.counter.findUnique({ where: { id: 1 } });
      if (calls <= conflicts) await addOne.model(other);
      await write(tx);
      return 'done';
    }).catch((error) => error.code);
    return { outcome, calls, added: (await value()) - start };
  };

  try {
    for (const write of [addOne.model, addOne.raw]) {
      assert.deepEqual(await run(write, 1), { outcome: 'done', calls: 2, added: 2 }, 'serializable-retry');
    }
    assert.deepEqual(await run(addOne.model, 9), { outcome: 'P2034', calls: 3, added: 3 });

    const refusal = new Error('refused');
    const start = await value();
    let calls = 0;
    await assert.rejects(
      withSerializableRetry(db, async (tx) => {
        calls += 1;
        await addOne.model(tx);
        throw refusal;
      }),
      (error) => error === refusal,
    );
    assert.equal(calls, 1);
    assert.equal(await value(), start);

    const options = {
      strict: true, noUncheckedIndexedAccess: true, exactOptionalPropertyTypes: true,
      noEmit: true, skipLibCheck: true, allowImportingTsExtensions: true,
      target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.NodeNext,
      moduleResolution: ts.ModuleResolutionKind.NodeNext,
    };
    const file = fileURLToPath(new URL('../src/db/transaction.ts', import.meta.url));
    const problems = ts.getPreEmitDiagnostics(ts.createProgram([file], options));
    assert.deepEqual(problems.map((p) => ts.flattenDiagnosticMessageText(p.messageText, ' ')), []);
  } finally {
    await db.$disconnect();
    await other.$disconnect();
  }
});
