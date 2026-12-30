import { readdirSync, lstatSync, readFileSync } from 'node:fs';
import { join, posix, resolve } from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';

const hash = b => createHash('sha256').update(b).digest('hex');
const excluded = p => p.split('/').some(x => ['receipt', 'receipts', 'cache', '.cache', 'output', 'outputs'].includes(x)) || /(^|\/)release\.(json|yaml)$/.test(p);
const cmp = (a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b));
const get = (o, p) => p.split('.').reduce((v, k) => v?.[k], o);
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const safePath = p => typeof p === 'string' && p.length > 0 && !p.startsWith('/') && !/[\\\x00-\x1f\x7f]/.test(p) && p.split('/').every(x => x && x !== '.' && x !== '..');

const MESSAGES = {
  read_error: 'Không đọc được file hoặc thư mục', symlink: 'Không được dùng symlink', file_type: 'Không phải file thường',
  file_too_large: 'File lớn hơn 1 MiB', invalid_utf8: 'File không phải UTF-8', cr_bytes: 'Dòng phải kết thúc bằng LF, không dùng CR',
  file_unknown: 'File không thuộc loại nào trong format.json', format_invalid: 'format.json thiếu hoặc không đọc được',
  format_unsupported: 'format.json có từ khóa hoặc giá trị mà công cụ chưa hỗ trợ', json: 'JSON không hợp lệ', container: 'File phải chứa một mảng JSON',
  markdown_block: 'Mỗi tiêu đề ### cần đúng một khối metadata ngay bên dưới', rule_body: 'Thân rule thiếu Sai, Đúng, Kiểm hoặc Không áp dụng khi',
  unknown_field: 'Trường không có trong format', required: 'Thiếu trường bắt buộc', type: 'Sai kiểu hoặc ngoài các giá trị cho phép',
  limit: 'Ngoài giới hạn độ dài, số lượng hoặc giá trị', pattern: 'Sai mẫu ký tự', map_key: 'Khóa không được rỗng', condition: 'Không thỏa điều kiện giữa các trường',
  receipt_missing: 'Không có file receipt tương ứng', receipt_mismatch: 'Nội dung receipt không khớp digest', id_folder: 'id phải trùng tên thư mục',
  duplicate_id: 'id bị trùng', reference_missing: 'Trỏ tới id không tồn tại', requires_cycle: 'requires tạo thành vòng', case_stack: 'Case phải khai stack của thư mục chứa nó',
  path_invalid: 'Đường dẫn không hợp lệ hoặc thoát thư mục', path_missing: 'File được trỏ tới không tồn tại', placeholders: 'Danh sách placeholders không khớp chỗ dùng',
};

export function validate(root = 'library') {
  root = resolve(root);
  const errors = [], warnings = [], files = new Map(), refs = [], records = [], objects = [];
  const add = (code, file, at = '', warning = false) => (warning ? warnings : errors).push({ code, file, at, message: MESSAGES[code] });
  function walk(dir, prefix = '') {
    let entries;
    try { entries = readdirSync(dir).sort(cmp); } catch { add('read_error', prefix || '.', ''); return; }
    for (const name of entries) {
      const p = prefix ? `${prefix}/${name}` : name, full = join(dir, name);
      let st;
      try { st = lstatSync(full); } catch { add('read_error', p); continue; }
      if (st.isSymbolicLink()) { add('symlink', p); continue; }
      if (st.isDirectory()) { walk(full, p); continue; }
      if (!st.isFile()) { add('file_type', p); continue; }
      if (st.size > 1048576) { add('file_too_large', p); continue; }
      let bytes, text;
      try { bytes = readFileSync(full); text = new TextDecoder('utf-8', { fatal: true }).decode(bytes); } catch { add('invalid_utf8', p); continue; }
      if (bytes.includes(13)) add('cr_bytes', p);
      files.set(p, { bytes, text });
      if (!excluded(p)) records.push(`${p}\0${hash(bytes)}\n`);
    }
  }
  walk(root);
  records.sort((a, b) => cmp(a.slice(0, a.indexOf('\0')), b.slice(0, b.indexOf('\0'))));
  const resultDigest = hash(records.join(''));
  let format;
  try { format = JSON.parse(files.get('format.json').text); } catch { add('format_invalid', 'format.json'); return finish(); }
  function unsupported(obj, allowed, at) {
    if (!object(obj)) { add('format_unsupported', 'format.json', at); return; }
    for (const k of Object.keys(obj)) if (!allowed.includes(k)) add('format_unsupported', 'format.json', `${at}.${k}`);
  }
  unsupported(format, ['format_version','vocabulary','conventions','types','conditions','digest','files'], '');
  const vocabulary = ['string','integer','enum','list','map','ref','nullable','min','max','pattern','required','unknown_fields','conditions'];
  unsupported(format.vocabulary, vocabulary, 'vocabulary');
  unsupported(format.conventions, ['path','map_path_keys','references','rule_body','supports','rights','receipt','transitions','unknown','placeholders'], 'conventions');
  unsupported(format.digest, ['algorithm','encoding','line_endings','paths','file_hash','record','aggregate','exclude','scope'], 'digest');
  if (format.digest?.algorithm !== 'sha256' || format.digest?.encoding !== 'UTF-8' || format.digest?.line_endings !== 'LF') add('format_unsupported','format.json','digest');
  const types = format.types || {};
  function descriptor(d, at) {
    unsupported(d, ['type','min','max','pattern','required','nullable','values','items','ref'], at);
    if (!object(d)) return;
    if (!['string','integer','enum','list','map','ref'].includes(d.type)) add('format_unsupported','format.json',`${at}.type`);
    if (d.required !== undefined && typeof d.required !== 'boolean' || d.nullable !== undefined && typeof d.nullable !== 'boolean' || d.min !== undefined && !Number.isInteger(d.min) || d.max !== undefined && !Number.isInteger(d.max) || d.type === 'enum' && !Array.isArray(d.values)) add('format_unsupported','format.json',at);
    if (d.type === 'ref' && !types[d.ref]) add('format_unsupported','format.json',`${at}.ref`);
    if (d.type === 'list') descriptor(d.items, `${at}.items`);
    if (d.type === 'map') descriptor(d.values, `${at}.values`);
    if (d.pattern) try { new RegExp(d.pattern, 'u'); } catch { add('format_unsupported','format.json',`${at}.pattern`); }
  }
  for (const [t, spec] of Object.entries(types)) {
    unsupported(spec, ['fields','unknown_fields'], `types.${t}`);
    if (spec?.unknown_fields !== 'reject' || !object(spec.fields)) { add('format_unsupported','format.json',`types.${t}`); continue; }
    for (const [k,d] of Object.entries(spec.fields)) descriptor(d, `types.${t}.fields.${k}`);
  }
  for (const [i,c] of (format.conditions || []).entries()) {
    unsupported(c, ['types','if','if_non_null','require_non_null','require_non_empty','require_null','equals','require_exactly_one_non_null','severity'], `conditions.${i}`);
    if (!Array.isArray(c.types) || c.types.some(t => !types[t]) || (c.severity !== undefined && !['warning','error'].includes(c.severity))) add('format_unsupported','format.json',`conditions.${i}`);
    for (const k of ['require_non_null','require_non_empty','require_null','require_exactly_one_non_null']) if (c[k] !== undefined && (!Array.isArray(c[k]) || c[k].some(x => typeof x !== 'string'))) add('format_unsupported','format.json',`conditions.${i}.${k}`);
  }
  for (const [i,c] of (format.conditions || []).entries()) {
    if (!object(c)) continue;
    for (const k of ['if','equals']) if (c[k] !== undefined && !object(c[k])) add('format_unsupported','format.json',`conditions.${i}.${k}`);
    const names = [...Object.keys(c.if || {}), ...Object.keys(c.equals || {}), ...['require_non_null','require_non_empty','require_null','require_exactly_one_non_null'].flatMap(k => Array.isArray(c[k]) ? c[k] : []), ...(c.if_non_null ? [c.if_non_null] : [])];
    for (const t of Array.isArray(c.types) ? c.types : []) for (const n of names) if (!types[t]?.fields?.[String(n).split('.')[0]]) add('format_unsupported','format.json',`conditions.${i}.${n}`);
  }
  const fileSpecs = format.files || {};
  for (const [p,s] of Object.entries(fileSpecs)) {
    if (p === 'base') continue;
    if (p === 'markdown_blocks') { unsupported(s, ['fence','position','body','body_must_contain'], 'files.markdown_blocks'); continue; }
    unsupported(s, ['holds','container','id_equals'], `files.${p}`);
    if (!['text','json_object','json_array','markdown_blocks'].includes(s?.container) || (s.holds && !types[s.holds])) add('format_unsupported','format.json',`files.${p}`);
  }
  const patterns = Object.entries(fileSpecs).filter(([k]) => k !== 'base' && k !== 'markdown_blocks').map(([p,s]) => [new RegExp('^' + p.split('/').map(x => x === '<id>' ? '([^/]+)' : x === '<nn>.json' ? '[0-9]{2}\\.json' : x === '<name>.json' ? '[^/]+\\.json' : x.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('/') + '$'), s]);
  function val(v,d,file,at) {
    if (v === null && d.nullable) return;
    if (d.type === 'ref' && ['source','verification'].includes(d.ref)) { check(v,d.ref,file,at); return; }
    const ok = d.type === 'string' || d.type === 'ref' ? typeof v === 'string' : d.type === 'integer' ? Number.isInteger(v) : d.type === 'list' ? Array.isArray(v) : d.type === 'map' ? object(v) : d.type === 'enum' ? d.values?.some(x => x === v) : false;
    if (!ok) { add('type',file,at); return; }
    if (d.type === 'ref') { refs.push({type:d.ref,id:v,file,at}); return; }
    const n = typeof v === 'string' ? [...v].length : Array.isArray(v) ? v.length : object(v) ? Object.keys(v).length : v;
    if ((d.min !== undefined && n < d.min) || (d.max !== undefined && n > d.max)) add('limit',file,at);
    if (d.pattern && typeof v === 'string' && !new RegExp(d.pattern,'u').test(v)) add('pattern',file,at);
    if (d.type === 'list') v.forEach((x,i) => val(x,d.items,file,`${at}.${i}`));
    if (d.type === 'map') for (const [k,x] of Object.entries(v)) { if (!k) add('map_key',file,at); val(x,d.values,file,`${at}.${k}`); }
  }
  function check(v,t,file,at = '') {
    const spec = types[t]; if (!spec || !object(v)) { add('type',file,at); return; }
    for (const k of Object.keys(v)) if (!Object.hasOwn(spec.fields,k)) add('unknown_field',file,at ? `${at}.${k}` : k);
    for (const [k,d] of Object.entries(spec.fields)) {
      const loc = at ? `${at}.${k}` : k;
      if (!Object.hasOwn(v,k)) { if (d.required) add('required',file,loc); } else val(v[k],d,file,loc);
    }
    for (const c of format.conditions || []) {
      if (!c.types?.includes(t) || (c.if && !Object.entries(c.if).every(([k,x]) => get(v,k) === x)) || (c.if_non_null && get(v,c.if_non_null) == null)) continue;
      const warning = c.severity === 'warning';
      for (const k of c.require_non_null || []) if (get(v,k) == null) add('condition',file,at ? `${at}.${k}` : k,warning);
      for (const k of c.require_non_empty || []) if (!Array.isArray(get(v,k)) || !get(v,k).length) add('condition',file,at ? `${at}.${k}` : k,warning);
      for (const k of c.require_null || []) if (get(v,k) != null) add('condition',file,at ? `${at}.${k}` : k,warning);
      for (const [k,x] of Object.entries(c.equals || {})) if (get(v,k) !== x) add('condition',file,at ? `${at}.${k}` : k,warning);
      if (c.require_exactly_one_non_null && c.require_exactly_one_non_null.filter(k => get(v,k) != null).length !== 1) add('condition',file,at,warning);
    }
    for (const k of ['receipt','receipt_digest']) if (typeof v[k] === 'string' && /^[a-f0-9]{64}$/.test(v[k])) {
      const receipt = files.get(`receipts/${v[k]}.json`);
      if (!receipt) add('receipt_missing',file,at ? `${at}.${k}` : k);
      else if (hash(receipt.bytes) !== v[k]) add('receipt_mismatch',file,at ? `${at}.${k}` : k);
    }
  }
  function register(v,t,p,folder,at = '') { check(v,t,p,at); if (object(v)) objects.push({v,t,p,folder,at}); }
  for (const [p,{text}] of files) {
    if (p === 'format.json' || excluded(p)) continue;
    const hit = patterns.map(([re,s]) => [re.exec(p),s]).find(([m]) => m);
    if (!hit) continue;
    const [m,s] = hit, folder = m[1];
    if (s.container === 'text') continue;
    if (s.container === 'markdown_blocks') {
      const sections = text.split(/^###\s+.+$/m).slice(1);
      if (!sections.length && text.trim()) add('markdown_block',p);
      for (const [i,section] of sections.entries()) {
        const fence = fileSpecs.markdown_blocks.fence;
        const escaped = fence.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
        const match = section.match(new RegExp(`^\\s*${escaped}\\s*\\n([\\s\\S]*?)\\n\`\`\`(?:\\s*\\n|$)`));
        if (!match || section.split(fence).length !== 2) { add('markdown_block',p,`${i}`); continue; }
        const body = section.slice(match[0].length);
        for (const token of fileSpecs.markdown_blocks.body_must_contain || []) if (!body.includes(token)) add('rule_body',p,`${i}`);
        try { register(JSON.parse(match[1]),s.holds,p,folder,`${i}`); } catch { add('json',p,`${i}`); }
      }
    } else {
      let v; try { v = JSON.parse(text); } catch { add('json',p); continue; }
      if (s.container === 'json_array') { if (!Array.isArray(v)) add('container',p); else v.forEach((x,i) => register(x,s.holds,p,folder,`${i}`)); }
      else { register(v,s.holds,p,folder); if (s.id_equals && v?.id !== folder) add('id_folder',p,'id'); }
    }
  }
  const ids = new Map();
  for (const o of objects) if (typeof o.v.id === 'string') { const key = `${o.t}:${o.v.id}`; if (ids.has(key)) add('duplicate_id',o.p,o.at); else ids.set(key,o); }
  for (const r of refs) if (!ids.has(`${r.type}:${r.id}`)) add('reference_missing',r.file,r.at);
  const used = new Set(['format.json']);
  for (const p of files.keys()) if (patterns.some(([re]) => re.test(p))) used.add(p);
  function pathRef(o, p, at) {
    if (!safePath(p)) { add('path_invalid',o.p,at); return; }
    const dest = `stacks/${o.folder}/${p}`;
    if (!files.has(dest)) add('path_missing',o.p,at); else used.add(dest);
  }
  for (const o of objects) {
    const {v,t,p,folder} = o;
    if (t === 'case' && Array.isArray(v.stacks) && !v.stacks.includes(folder)) add('case_stack',p,'stacks');
    if (t === 'file_template') {
      const helper = `stacks/${folder}/${String(v.test || '').replace(/\.test\.mjs$/, '')}.app/`;
      if (v.test?.endsWith('.test.mjs')) for (const file of files.keys()) if (file.startsWith(helper)) used.add(file);
      const names = new Set([...`${v.content || ''} ${v.path_pattern || ''}`.matchAll(/\{\{([^{}]+)\}\}/g)].map(m => m[1]));
      const listed = new Set(Array.isArray(v.placeholders) ? v.placeholders : []);
      if ([...names].some(x => !listed.has(x)) || [...listed].some(x => !names.has(x))) add('placeholders',p,'placeholders');
    }
    if (!folder) continue;
    if (t === 'stack' && Array.isArray(v.test_templates)) for (const name of v.test_templates) {
      const helper = `stacks/${folder}/${String(name).replace(/(\.(test|spec))?\.[a-z]+$/, '')}.app/`;
      for (const file of files.keys()) if (file.startsWith(helper)) used.add(file);
    }
    const keys = t === 'stack' ? ['rule_paths','review_path','checks_path','test_templates','file_templates','syntax_path','structure_path'] : t === 'case' ? ['test_template'] : t === 'file_template' ? ['test'] : t === 'check' ? ['positive','negative','exceptions'] : [];
    for (const k of keys) for (const x of Array.isArray(v[k]) ? v[k] : v[k] == null ? [] : [v[k]]) pathRef(o,x,k);
    if (t === 'case') for (const k of ['before','after']) if (object(v[k])) for (const x of Object.keys(v[k])) if (!safePath(x)) add('path_invalid',p,k);
  }
  const state = new Map();
  function visit(o) { const id = o.v.id; if (state.get(id) === 1) { add('requires_cycle',o.p,'requires'); return; } if (state.get(id) === 2) return; state.set(id,1); for (const r of Array.isArray(o.v.requires) ? o.v.requires : []) { const next = ids.get(`stack:${r}`); if (next) visit(next); } state.set(id,2); }
  for (const o of objects.filter(x => x.t === 'stack')) visit(o);
  for (const p of files.keys()) if (!excluded(p) && !used.has(p)) add('file_unknown',p);
  function finish() {
    const sort = (a,b) => cmp(a.file,b.file) || cmp(a.at,b.at) || cmp(a.code,b.code);
    errors.sort(sort); warnings.sort(sort);
    return { errors, warnings, digest: resultDigest, stacks: objects.filter(x => x.t === 'stack').map(x => x.v.id).filter(x => typeof x === 'string').sort(cmp) };
  }
  return finish();
}
export function digest(root = 'library') { return validate(root).digest; }
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const args = process.argv.slice(2), root = args.find(x => x !== '--json') || 'library', result = validate(root);
  console.log(JSON.stringify(result, null, args.includes('--json') ? 0 : 2));
  if (result.errors.length) process.exitCode = 1;
}
