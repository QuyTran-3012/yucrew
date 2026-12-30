import 'reflect-metadata';
import ts from 'typescript';
import { fileURLToPath } from 'node:url';
import { Test } from '@nestjs/testing';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { {{name}}Service, {{name}}StoreToken, Missing{{name}} } from '../src/{{file}}/{{file}}.service.ts';
test('service-result-missing-failure', async () => {
  const failure = new Error('store failed');
  const cancelled = new Error('cancelled');
  const store = { find: async (id, signal) => signal?.aborted ? Promise.reject(cancelled) : id === 'found' ? { id } : id === 'fail' ? Promise.reject(failure) : undefined };
  const module = await Test.createTestingModule({ providers: [{{name}}Service, { provide: {{name}}StoreToken, useValue: store }] }).compile();
  try {
    const service = module.get({{name}}Service);
    assert.deepEqual(await service.find('found'), { id: 'found' }, 'found');
    await assert.rejects(service.find('missing'), Missing{{name}}, 'missing');
    await assert.rejects(service.find('fail'), error => error === failure, 'failure preserved');
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(service.find('found', controller.signal), error => error === cancelled, 'cancellation preserved');
  } finally { await module.close(); }
});

test('strict-types', () => {
  const options = { strict: true, noUncheckedIndexedAccess: true, exactOptionalPropertyTypes: true,
    noEmit: true, skipLibCheck: true, experimentalDecorators: true, emitDecoratorMetadata: true,
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext };
  const program = ts.createProgram([fileURLToPath(new URL('../src/{{file}}/{{file}}.service.ts', import.meta.url))], options);
  assert.equal(ts.getPreEmitDiagnostics(program).length, 0, 'strict diagnostics');
});
