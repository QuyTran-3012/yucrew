import 'reflect-metadata';
import ts from 'typescript';
import { fileURLToPath } from 'node:url';
import { Test } from '@nestjs/testing';
import { ExecutionContextHost } from '@nestjs/core/helpers/execution-context-host.js';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { {{name}}Filter, Missing{{name}} } from '../src/{{file}}/{{file}}.filter.ts';
test('filter-known-and-unknown', async () => {
  const module = await Test.createTestingModule({ providers: [{{name}}Filter] }).compile();
  try {
    const filter = module.get({{name}}Filter);
    const output = [];
    const logs = [];
    filter.logger.error = (...args) => logs.push(args);
    const response = { status: code => ({ json: body => output.push({ code, body }) }) };
    const host = new ExecutionContextHost([{}, response, () => {}]);
    filter.catch(new Missing{{name}}(), host);
    assert.deepEqual(output.pop(), { code: 404, body: { code: 'NOT_FOUND' } }, 'known');
    filter.catch(new Error('private'), host);
    assert.deepEqual(output.pop(), { code: 500, body: { code: 'INTERNAL_ERROR' } }, 'unknown redacted');
    assert.equal(logs.length, 1, 'unknown logged');
    assert.match(logs[0][1], /^    at .*filter\.test\.mjs/, 'place logged');
    assert.ok(!logs[0].join().includes('private'), 'message not logged');
    filter.catch('private', host);
    assert.equal(output.pop().code, 500, 'thrown text');
    assert.ok(!logs[1].join().includes('private'), 'thrown text not logged');
  } finally { await module.close(); }
});

test('strict-types', () => {
  const options = { strict: true, noUncheckedIndexedAccess: true, exactOptionalPropertyTypes: true,
    noEmit: true, skipLibCheck: true, experimentalDecorators: true, emitDecoratorMetadata: true,
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext };
  const program = ts.createProgram([fileURLToPath(new URL('../src/{{file}}/{{file}}.filter.ts', import.meta.url))], options);
  assert.equal(ts.getPreEmitDiagnostics(program).length, 0, 'strict diagnostics');
});
