import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { validate } from './validate.mjs';

test('thư viện rỗng hợp lệ', () => {
  const root = mkdtempSync(join(tmpdir(), 'library-'));
  try {
    copyFileSync('library/format.json', join(root, 'format.json'));
    assert.deepEqual(validate(root).errors, []);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

import { readFileSync, writeFileSync, mkdirSync, symlinkSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { digest } from './validate.mjs';
const docs = readFileSync('docs/operations/library-format.md', 'utf8');
const examples = [...docs.matchAll(/Ví dụ (hợp lệ|không hợp lệ) \(`([^`]+)`\):\s*```json\s*\n([^\n]+)\n```/g)].map(m => ({valid:m[1] === 'hợp lệ', type:m[2], value:JSON.parse(m[3])}));
const example = (t, valid = true) => structuredClone(examples.find(x => x.type === t && x.valid === valid).value);
const ruleBody = '\nSai: a\nĐúng: b\nKiểm: c\nKhông áp dụng khi: d\n';
function fixture(fn) {
  const root = mkdtempSync(join(tmpdir(), 'library-'));
  const put = (p,v) => { const path = join(root,p); mkdirSync(join(path,'..'),{recursive:true}); writeFileSync(path, typeof v === 'string' || Buffer.isBuffer(v) ? v : JSON.stringify(v)); };
  const stack = example('stack');
  put('format.json',readFileSync('library/format.json'));
  put('stacks/stack-one/stack.yaml',stack);
  put('stacks/stack-one/rules.md',`### Rule\n\`\`\`json library-rule\n${JSON.stringify(example('rule'))}\n\`\`\`\n${ruleBody}`);
  put('stacks/stack-one/checks.json',[example('check')]);
  put('stacks/stack-one/cases/01.json',example('case'));
  put('stacks/stack-one/templates/test.json',example('file_template'));
  put('stacks/stack-one/review.md','review\n');
  put('stacks/stack-one/test-template.test.mjs','test\n');
  try { fn({root,put,stack}); } finally { rmSync(root,{recursive:true,force:true}); }
}
const codes = root => validate(root).errors.map(x => x.code);
const cases = [
  ['unknown_field', ({put,stack}) => { stack.extra = 1; put('stacks/stack-one/stack.yaml',stack); }],
  ['required', ({put,stack}) => { delete stack.scopes; put('stacks/stack-one/stack.yaml',stack); }],
  ['type', ({put,stack}) => { stack.scopes = 1; put('stacks/stack-one/stack.yaml',stack); }],
  ['limit', ({put,stack}) => { stack.scopes = []; put('stacks/stack-one/stack.yaml',stack); }],
  ['pattern', ({put,stack}) => { stack.id = 'BAD'; put('stacks/stack-one/stack.yaml',stack); }],
  ['id_folder', ({put,stack}) => { stack.id = 'other'; put('stacks/stack-one/stack.yaml',stack); }],
  ['reference_missing', ({put,stack}) => { stack.requires = ['missing']; put('stacks/stack-one/stack.yaml',stack); }],
  ['requires_cycle', ({put,stack}) => { stack.requires = ['stack-one']; put('stacks/stack-one/stack.yaml',stack); }],
  ['path_invalid', ({put,stack}) => { stack.review_path = '../outside'; put('stacks/stack-one/stack.yaml',stack); }],
  ['path_missing', ({put,stack}) => { stack.review_path = 'absent.md'; put('stacks/stack-one/stack.yaml',stack); }],
  ['duplicate_id', ({put}) => put('stacks/stack-one/cases/02.json',example('case'))],
  ['case_stack', ({put}) => { const x = example('case'); x.stacks = []; put('stacks/stack-one/cases/01.json',x); }],
  ['placeholders', ({put}) => { const x = example('file_template'); x.content = '{{name}}'; put('stacks/stack-one/templates/test.json',x); }],
  ['condition', ({put}) => put('stacks/stack-one/checks.json',[example('check',false)])],
  ['rule_body', ({put}) => put('stacks/stack-one/rules.md',`### Rule\n\`\`\`json library-rule\n${JSON.stringify(example('rule'))}\n\`\`\`\n`)],
  ['markdown_block', ({put}) => put('stacks/stack-one/rules.md','### Rule\nmissing\n')],
  ['container', ({put}) => put('stacks/stack-one/checks.json',{})],
  ['file_unknown', ({put}) => put('stray.txt','x')],
  ['cr_bytes', ({put}) => put('stacks/stack-one/review.md','x\r\n')],
  ['invalid_utf8', ({put}) => put('stacks/stack-one/review.md',Buffer.from([255]))],
  ['file_too_large', ({put}) => put('stacks/stack-one/review.md','x'.repeat(1048577))],
  ['symlink', ({root}) => symlinkSync('review.md',join(root,'stacks/stack-one/link'))],
  ['receipt_missing', ({put}) => { const x = example('check'); x.receipt = 'a'.repeat(64); put('stacks/stack-one/checks.json',[x]); }],
  ['receipt_mismatch', ({put}) => { const x = example('check'); x.receipt = 'a'.repeat(64); put('stacks/stack-one/checks.json',[x]); put(`receipts/${x.receipt}.json`,'{}'); }],
  ['format_unsupported', ({put}) => { const f = JSON.parse(readFileSync('library/format.json')); f.types.rule.fields.id.mystery = true; put('format.json',f); }],
];
for (const [code,mutate] of cases) test(code, () => fixture(f => { mutate(f); assert.ok(codes(f.root).includes(code)); }));
test('base hợp lệ và kết quả ổn định', () => fixture(({root}) => { assert.deepEqual(validate(root).errors,[]); assert.deepEqual(validate(root),validate(root)); }));
test('digest theo bản ghi SHA-256', () => fixture(({root}) => {
  const paths = ['format.json','stacks/stack-one/cases/01.json','stacks/stack-one/checks.json','stacks/stack-one/review.md','stacks/stack-one/rules.md','stacks/stack-one/stack.yaml','stacks/stack-one/templates/test.json','stacks/stack-one/test-template.test.mjs'];
  const h = b => createHash('sha256').update(b).digest('hex');
  const expected = h(paths.map(p => `${p}\0${h(readFileSync(join(root,p)))}\n`).join(''));
  assert.equal(digest(root),expected);
}));
test('mọi ví dụ tài liệu: hợp lệ qua, không hợp lệ bị từ chối', () => {
  assert.equal(examples.length,16);
  for (const x of examples) fixture(({root,put}) => {
    if (x.type === 'stack') put('stacks/stack-one/stack.yaml',x.value);
    else if (x.type === 'rule') put('stacks/stack-one/rules.md',`### Rule\n\`\`\`json library-rule\n${JSON.stringify(x.value)}\n\`\`\`\n${ruleBody}`);
    else if (x.type === 'case') put('stacks/stack-one/cases/01.json',x.value);
    else if (x.type === 'check') put('stacks/stack-one/checks.json',[x.value]);
    else if (x.type === 'file_template') put('stacks/stack-one/templates/test.json',x.value);
    else if (x.type === 'source') { const v = example('rule'); v.sources = [x.value]; put('stacks/stack-one/rules.md',`### Rule\n\`\`\`json library-rule\n${JSON.stringify(v)}\n\`\`\`\n${ruleBody}`); }
    else if (x.type === 'verification') { const v = example('case'); v.verification = x.value; put('stacks/stack-one/cases/01.json',v); }
    else { const f = JSON.parse(readFileSync(join(root,'format.json'))); f.files['declaration.json'] = {holds:'release',container:'json_object'}; put('format.json',f); put('declaration.json',x.value); }
    assert.equal(validate(root).errors.length === 0,x.valid,`${x.type} ${x.valid}`);
  });
});
test('receipt khớp nội dung', () => fixture(({root,put}) => {
  const bytes = '{"ok":true}\n';
  const sum = createHash('sha256').update(bytes).digest('hex');
  const x = example('check'); x.receipt = sum;
  put('stacks/stack-one/checks.json',[x]); put(`receipts/${sum}.json`,bytes);
  assert.deepEqual(validate(root).errors,[]);
}));
test('cảnh báo rule bắt buộc thiếu checks', () => fixture(({root,put}) => {
  const x = example('rule'); x.level = 'required'; x.checks = [];
  put('stacks/stack-one/rules.md',`### Rule\n\`\`\`json library-rule\n${JSON.stringify(x)}\n\`\`\`\n${ruleBody}`);
  const r = validate(root); assert.deepEqual(r.errors,[]); assert.ok(r.warnings.some(x => x.code === 'condition'));
}));
test('digest bỏ qua receipt và cache', () => fixture(({root,put}) => {
  const before = digest(root); put('receipts/test.json','{}'); put('cache/other.txt','x'); assert.equal(digest(root),before);
}));
test('CLI JSON và mã thoát', async () => {
  const {spawnSync} = await import('node:child_process');
  fixture(({root,put}) => {
    const ok = spawnSync(process.execPath,['tools/library/validate.mjs',root,'--json'],{encoding:'utf8'});
    assert.equal(ok.status,0); assert.equal(JSON.parse(ok.stdout).errors.length,0);
    put('stray.txt','x');
    const bad = spawnSync(process.execPath,['tools/library/validate.mjs',root,'--json'],{encoding:'utf8'});
    assert.equal(bad.status,1); assert.ok(JSON.parse(bad.stdout).errors.some(x => x.code === 'file_unknown'));
  });
});
test('hai stack tạo vòng requires', () => fixture(({root,put,stack}) => {
  stack.requires = ['stack-two']; put('stacks/stack-one/stack.yaml',stack);
  const two = {...stack,id:'stack-two',requires:['stack-one'],rule_paths:['rules.md'],cases:[]};
  put('stacks/stack-two/stack.yaml',two); put('stacks/stack-two/rules.md',''); put('stacks/stack-two/review.md','review'); put('stacks/stack-two/checks.json',[]); put('stacks/stack-two/test-template.test.mjs','test');
  assert.ok(codes(root).includes('requires_cycle'));
}));
test('placeholder khai báo và sử dụng khớp', () => fixture(({root,put}) => {
  const v = example('file_template'); v.content = '{{name}}'; v.placeholders = ['name'];
  put('stacks/stack-one/templates/test.json',v); assert.deepEqual(validate(root).errors,[]);
}));
for (const [name, mutate] of [
  ['require_non_null', x => { x.origin = 'real'; x.project_id = null; }],
  ['require_null', x => { x.version_independent = true; x.versions = {node:'1'}; }],
  ['equals', x => { x.rights = null; x.state = 'approved'; }],
  ['if_non_null', x => { x.sources[0].path = null; x.sources[0].url = 'https://example.com'; x.sources[0].accessed = null; }],
  ['require_exactly_one_non_null', x => { x.sources[0].url = 'https://example.com'; x.sources[0].accessed = '2026-12-27'; }],
]) test(`condition ${name}`, () => fixture(({root,put}) => {
  const x = example('case'); mutate(x); put('stacks/stack-one/cases/01.json',x); assert.ok(codes(root).includes('condition'));
}));
test('điều kiện trỏ tới trường không tồn tại thì format bị từ chối', () => fixture(({root,put}) => {
  const f = JSON.parse(readFileSync('library/format.json')); f.conditions.push({types:['case'],if:{no_such_field:1},require_non_null:['title']});
  put('format.json',f); assert.ok(codes(root).includes('format_unsupported'));
}));
test('mỗi mã lỗi có câu giải thích riêng, không lộ nội dung', () => {
  const seen = new Map();
  for (const [code,mutate] of cases) fixture(f => { mutate(f); const e = validate(f.root).errors.find(x => x.code === code); assert.ok(e.message, code); seen.set(code,e.message); });
  assert.equal(new Set(seen.values()).size, seen.size);
});
test('file samples.test.mjs của stack được nhận', () => fixture(({root,put}) => { put('stacks/stack-one/samples.test.mjs','test'); assert.deepEqual(validate(root).errors,[]); }));
