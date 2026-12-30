// library-expected: page-record
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('page-record', async () => {
  const base = process.env.AEGIS_BASE_URL;
  const good = await fetch(base + '/sample/example');
  assert.match(await good.text(), /Example/);
  const missing = await fetch(base + '/sample/missing');
  assert.equal(missing.status, 404);
});

test('source-failure-is-not-a-missing-page', async () => {
  const { readFile } = await import('node:fs/promises');
  const { default: ts } = await import('typescript');
  let source = await readFile('/build/app/app/{{name}}/[slug]/page.tsx', 'utf8');
  const swap = (from, to) => { assert.ok(source.includes(from), from); source = source.replace(from, to); };
  swap("import { notFound } from 'next/navigation';", "const notFound = () => { throw new Error('404'); };");
  swap("return slug === 'example' ? { title: 'Example' } : null;", "throw new Error('source down');");
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React } }).outputText;
  const { default: Page } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  await assert.rejects(Page({ params: Promise.resolve({ slug: 'example' }) }), /source down/, 'failure-kept');
});
