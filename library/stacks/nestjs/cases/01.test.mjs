// library-expected: module-starts
import 'reflect-metadata';
import { Test } from '@nestjs/testing';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { LookupModule, Lookup } from '../app.ts';
test('module-starts', async () => {
  let module;
  try { module = await Test.createTestingModule({ imports: [LookupModule] }).compile(); }
  catch (error) { if (!String(error.message).includes('Symbol(SOURCE)')) throw error; }
  assert.ok(module, 'module-starts');
  try { assert.equal(module.get(Lookup).read(), 'local'); } finally { await module.close(); }
});
