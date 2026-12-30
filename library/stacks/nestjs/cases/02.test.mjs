// library-expected: shared-cache
import 'reflect-metadata';
import { Test } from '@nestjs/testing';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CacheModule, LabelCache, READER } from '../app.ts';
test('shared-cache', async () => {
  const module = await Test.createTestingModule({ imports: [CacheModule] }).compile();
  try {
    module.get(LabelCache).put('A7', 'ready');
    assert.equal(module.get(READER).get('A7'), 'ready', 'shared-cache');
  } finally { await module.close(); }
});
