// library-expected: templates/repository.test.mjs::repository-contract
import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { fileURLToPath } from 'node:url';
import { PrismaClient } from '../src/generated/prisma/client.ts';
import { PrismaPg } from '@prisma/adapter-pg';
import { listUsers } from '../src/users/user-repository.ts';

test('templates/repository.test.mjs::repository-contract', async () => {
  const db = new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });
  try {
    const rows = await listUsers(db, 'email', 3);
    assert.deepEqual(rows, [{ id: 2, email: 'a@example.test' }, { id: 3, email: 'a@example.test' }, { id: 1, email: 'z@example.test' }], 'repository-contract');
    assert.deepEqual((await listUsers(db, 'id', 2)).map(row => row.id), [1, 2]);
    await assert.rejects(listUsers(db, 'passwordHash', 3), /INVALID_SORT/);
    await assert.rejects(listUsers(db, 'id', 0), /INVALID_LIMIT/);
    const options = { strict: true, noUncheckedIndexedAccess: true, exactOptionalPropertyTypes: true, noEmit: true, skipLibCheck: true, allowImportingTsExtensions: true, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext };
    const program = ts.createProgram([fileURLToPath(new URL('../src/users/user-repository.ts', import.meta.url))], options);
    assert.equal(ts.getPreEmitDiagnostics(program).length, 0, 'strict diagnostics');
  } finally { await db.$disconnect(); }
});
