// library-expected: action-closed
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('action-closed', async () => {
  const html = await (await fetch(process.env.AEGIS_BASE_URL + '/')).text();
  assert.match(html, /Sign in/);
});

test('action-validates-and-propagates-failures', async () => {
  const { readFile } = await import('node:fs/promises');
  const ts = await import('typescript');
  let source = await readFile('/build/app/features/sample/actions.ts', 'utf8');
  source = source.replace("import { cookies } from 'next/headers';", 'const cookies = globalThis.testCookies;');
  source = source.replace('async function readSession(): Promise<Session | null> { return null; }', 'async function readSession(): Promise<Session | null> { return globalThis.testSession(); }');
  let written = null;
  globalThis.testCookies = async () => ({ set: (...args) => { written = args; } });
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  const { save } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  const form = new FormData(); form.set('density', 'compact');
  const previous = { status: 'invalid' };
  globalThis.testSession = async () => null;
  assert.equal((await save(previous, form)).status, 'unauthorized');
  globalThis.testSession = async () => ({ permissions: [] });
  assert.equal((await save(previous, form)).status, 'forbidden');
  globalThis.testSession = async () => ({ permissions: ['preferences:write'] });
  assert.equal((await save(previous, new FormData())).status, 'invalid');
  assert.equal(written, null);
  assert.equal((await save(previous, form)).status, 'ok');
  assert.equal(written[1], 'compact');
  globalThis.testSession = async () => { throw new Error('unavailable'); };
  await assert.rejects(save(previous, form), /unavailable/);
});
