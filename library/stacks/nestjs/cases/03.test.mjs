// library-expected: preview-allowed
import 'reflect-metadata';
import { Test } from '@nestjs/testing';
import { ExecutionContextHost } from '@nestjs/core/helpers/execution-context-host.js';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PreviewModule, PreviewGuard } from '../app.ts';
test('preview-allowed', async () => {
  const module = await Test.createTestingModule({ imports: [PreviewModule] }).compile();
  try {
    const guard = module.get(PreviewGuard);
    const context = id => new ExecutionContextHost([{ params: { id } }, {}, () => {}]);
    assert.equal(guard.canActivate(context('7')), true, 'preview-allowed');
    assert.equal(guard.canActivate(context('8')), false);
    assert.equal(guard.canActivate(context('07')), false);
  } finally { await module.close(); }
});
