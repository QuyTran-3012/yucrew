import 'reflect-metadata';
import ts from 'typescript';
import { fileURLToPath } from 'node:url';
import { Test } from '@nestjs/testing';
import { Reflector } from '@nestjs/core';
import { ExecutionContextHost } from '@nestjs/core/helpers/execution-context-host.js';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { {{name}}Guard, REQUIRED_RIGHT } from '../src/{{file}}/{{file}}.guard.ts';
test('guard-project-and-right', async () => {
  const module = await Test.createTestingModule({ providers: [{{name}}Guard, Reflector] }).compile();
  try {
    const handler = () => {};
    Reflect.defineMetadata(REQUIRED_RIGHT, 'read', handler);
    const context = request => new ExecutionContextHost([request, {}, () => {}], class {}, handler);
    const guard = module.get({{name}}Guard);
    assert.equal(guard.canActivate(context({ params: { projectId: 'a' }, actor: { projectId: 'a', rights: ['read'] } })), true, 'allowed');
    assert.equal(guard.canActivate(context({ params: { projectId: 'b' }, actor: { projectId: 'a', rights: ['read'] } })), false, 'other project');
    assert.equal(guard.canActivate(context({})), false, 'missing denied');
    assert.equal(guard.canActivate(context({ params: { projectId: 'a' }, actor: { projectId: 'a', rights: ['write'] } })), false, 'missing right');
    assert.equal(guard.canActivate(context(null)), false, 'null request');
    assert.equal(guard.canActivate(new ExecutionContextHost([{}, {}, () => {}], class {}, () => {})), false, 'missing metadata');
  } finally { await module.close(); }
});

test('strict-types', () => {
  const options = { strict: true, noUncheckedIndexedAccess: true, exactOptionalPropertyTypes: true,
    noEmit: true, skipLibCheck: true, experimentalDecorators: true, emitDecoratorMetadata: true,
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext };
  const program = ts.createProgram([fileURLToPath(new URL('../src/{{file}}/{{file}}.guard.ts', import.meta.url))], options);
  assert.equal(ts.getPreEmitDiagnostics(program).length, 0, 'strict diagnostics');
});
