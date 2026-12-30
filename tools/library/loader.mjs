import { registerHooks, createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const load = createRequire('/workspace/harness.cjs');
const ts = load('typescript');
registerHooks({
  load(url, context, nextLoad) {
    if (!url.startsWith('file:')) return nextLoad(url, context);
    const path = fileURLToPath(url);
    if (!path.startsWith('/workspace/') || path.includes('/node_modules/') || !/\.(tsx?|jsx|vue)$/.test(path)) return nextLoad(url, context);
    let source = readFileSync(path, 'utf8');
    if (path.endsWith('.vue')) {
      const sfc = load('@vue/compiler-sfc');
      const parsed = sfc.parse(source, { filename: path });
      if (parsed.errors.length) throw Error('sfc_invalid');
      source = sfc.compileScript(parsed.descriptor, { id: 'sample', inlineTemplate: true }).content;
    }
    const result = ts.transpileModule(source, { fileName: path, reportDiagnostics: true, compilerOptions: {
      module: ts.ModuleKind.ESNext, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
      experimentalDecorators: true, emitDecoratorMetadata: true, inlineSourceMap: true, inlineSources: true,
    }});
    if (result.diagnostics?.some(d => d.category === ts.DiagnosticCategory.Error)) throw Error('syntax_invalid');
    return { format: 'module', source: result.outputText, shortCircuit: true };
  },
});
