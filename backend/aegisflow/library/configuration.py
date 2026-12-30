"""Cấu hình và cây tool chuẩn dùng chung cho mẫu và project."""

import hashlib
import json
import re
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
TS = {
    "typescript": "5.9.3",
    "eslint": "9.39.5",
    "typescript-eslint": "8.77.0",
    "@types/node": "22.20.8",
}
REACT = {
    **TS,
    "react": "19.3.1",
    "react-dom": "19.3.1",
    "@types/react": "19.3.4",
    "@types/react-dom": "19.3.0",
    "eslint-plugin-react-hooks": "7.1.1",
    "@testing-library/react": "16.3.3",
    "@testing-library/dom": "10.4.2",
    "jsdom": "31.3.0",
}
NESTJS = {
    **TS,
    "@nestjs/common": "11.1.6",
    "@nestjs/core": "11.1.6",
    "@nestjs/testing": "11.1.6",
    "reflect-metadata": "0.2.2",
    "rxjs": "7.8.2",
}
PG = {"pg": "8.23.1", "@types/pg": "8.23.1"}
PYTHON = {"pytest": "9.2.0", "ruff": "0.17.8"}
PYTHON_RULES = {
    "fastapi-check-blocking-io": ("ASYNC210", "ASYNC212", "ASYNC230", "ASYNC251"),
    "fastapi-check-client-timeout": ("S113",),
    "python-check-async-blocking": ("ASYNC210", "ASYNC220", "ASYNC221", "ASYNC222", "ASYNC251"),
    "python-check-dangling-task": ("RUF006",),
    "python-check-mutable-default": ("B006",),
    "python-check-loop-closure": ("B023",),
    "python-check-shell": ("S602",),
    "sqlalchemy-check-built-sql": ("S608",),
}
DATABASE_PROFILES = {
    **{profile: "postgresql" for profile in ("sqlalchemy", "prisma", "typeorm", "drizzle")},
    "mysql": "mysql",
    "mongodb": "mongodb",
    "redis": "redis",
}
PROFILES = {
    "mysql": {**TS, "mysql2": "3.27.0"},
    "mongodb": {**TS, "mongodb": "7.10.1", "mongoose": "9.13.7"},
    "redis": {**TS, "redis": "6.4.0"},
    "rust": {
        "tokio": "1.55.1",
        "axum": "0.8.9",
        "tower": "0.5.3",
        "serde": "1.0.230",
        "serde_json": "1.0.157",
    },
    "playwright": {**TS, "@playwright/test": "1.64.1", "eslint-plugin-playwright": "2.12.3"},
    "jest": {
        **TS,
        "jest": "30.5.2",
        "@jest/globals": "30.5.2",
        "@swc/core": "1.16.32",
        "@swc/core-linux-x64-gnu": "1.16.32",
        "@swc/jest": "0.2.39",
        "ts-jest": "29.4.16",
        "supertest": "7.3.2",
        "eslint-plugin-jest": "29.18.14",
    },
    "prisma": {
        "prisma": "7.10.1",
        "@prisma/client": "7.10.1",
        "@prisma/adapter-pg": "7.10.1",
        "pg": "8.23.1",
        "typescript": "5.9.3",
        "eslint": "9.39.5",
        "typescript-eslint": "8.77.0",
    },
    "sqlalchemy": {
        **PYTHON,
        "sqlalchemy": "2.1.10",
        "alembic": "1.20.1",
        "psycopg": "3.3.11",
        "psycopg-binary": "3.3.11",
        "greenlet": "3.5.6",
        "anyio": "4.16.0",
    },
    "python": PYTHON,
    "fastapi": {**PYTHON, "fastapi": "0.168.4", "pydantic": "2.14.4", "httpx": "0.29.0", "anyio": "4.16.0"},
    "node": {},
    "typescript": TS,
    "react": REACT,
    "nextjs": {
        **REACT,
        "next": "16.4.6",
        "eslint-config-next": "16.4.6",
        "@playwright/test": "1.64.1",
    },
    "postgresql": {},
    "nestjs": NESTJS,
    "typeorm": {**NESTJS, **PG, "typeorm": "1.1.4", "@nestjs/typeorm": "12.0.4"},
    "drizzle": {**TS, **PG, "drizzle-orm": "0.45.4", "drizzle-kit": "0.31.11"},
    "vue": {
        **TS,
        "vue": "3.5.22",
        "@vue/test-utils": "2.4.6",
        "vue-tsc": "3.1.0",
        "jsdom": "31.3.0",
    },
}

RULES = {
    "playwright-check-await": {"playwright/missing-playwright-await": "error"},
    "playwright-check-web-first": {"playwright/prefer-web-first-assertions": "error"},
    "jest-check-valid-expect": {"jest/valid-expect": "error", "jest/valid-expect-in-promise": "error"},
    "jest-check-conditional-expect": {"jest/no-conditional-expect": "error"},
    "typescript-check-initialized-binding": {"no-use-before-define": ["error", {"functions": False}]},
    "typescript-check-finally-completion": {"no-unsafe-finally": "error"},
    "react-check-exhaustive-deps": {"react-hooks/exhaustive-deps": "error"},
    "react-check-rules-of-hooks": {"react-hooks/rules-of-hooks": "error"},
    "mysql-check-multiple-statements": {
        "no-restricted-syntax": [
            "error",
            {
                "selector": "Property[key.name='multipleStatements'][value.value=true]",
                "message": "Không bật đa câu lệnh cho pool ứng dụng.",
            },
        ]
    },
    "mongodb-check-strict-query": {
        "no-restricted-syntax": [
            "error",
            {
                "selector": "Property[key.name='strictQuery'][value.type='Literal'][value.value!='throw']",
                "message": "Chỉ `strictQuery: 'throw'` từ chối trường lạ trong filter.",
            },
            {
                "selector": "CallExpression[callee.property.name='set'][arguments.0.value='strictQuery']"
                "[arguments.1.type='Literal'][arguments.1.value!='throw']",
                "message": "Chỉ `strictQuery: 'throw'` từ chối trường lạ trong filter.",
            },
        ]
    },
    "redis-check-keys": {
        "no-restricted-syntax": [
            "error",
            {
                "selector": "CallExpression[callee.property.name='keys'][callee.object.name!='Object']"
                "[arguments.length=1]",
                "message": "`KEYS` duyệt toàn bộ database và chặn mọi client; dùng `scanIterator`.",
            },
        ]
    },
    "typeorm-check-synchronize": {
        "no-restricted-syntax": [
            "error",
            {
                "selector": "Property[key.name='synchronize'][value.value=true]",
                "message": "`synchronize` đổi hoặc xóa cột trên dữ liệu thật.",
            },
        ]
    },
    "drizzle-check-write-scope": {
        "no-restricted-syntax": [
            "error",
            {
                "selector": "AwaitExpression > CallExpression[callee.property.name='delete']"
                "[callee.object.name=/^(db|tx)$/]",
                "message": "`delete` không có `where` xóa cả bảng.",
            },
            {
                "selector": "AwaitExpression > CallExpression[callee.property.name='set']"
                "[callee.object.callee.property.name='update']",
                "message": "`update` không có `where` sửa cả bảng.",
            },
        ]
    },
    "prisma-check-unsafe-raw": {
        "no-restricted-properties": [
            "error",
            {"property": "$queryRawUnsafe"},
            {"property": "$executeRawUnsafe"},
        ]
    },
}


def canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def config_digest(tool: str) -> str:
    if tool in ("ruff", "pytest"):
        return sha(
            canonical(
                {
                    "python": (ROOT / "tools/library/python_tools.py").read_text(),
                    "rules": PYTHON_RULES,
                    "argv": CONFIG[tool],
                }
            )
        )
    return sha(
        canonical(
            {
                "harness": HARNESS,
                "project": PROJECT,
                "rules": RULES,
                "drop": DROP,
                "loader": (ROOT / "tools/library/loader.mjs").read_text(),
                "argv": CONFIG[tool],
            }
        )
    )


def sample_rules() -> dict[str, object]:
    """Gộp luật của mọi check; hai check dùng chung một luật ESLint thì gộp cả tùy chọn."""
    merged: dict[str, Any] = {}
    for name, value in (item for rules in RULES.values() for item in rules.items()):
        if name in merged and isinstance(value, list):
            merged[name] = [*merged[name], *value[1:]]
        else:
            merged[name] = value
    return merged


DROP = "process.setgroups([]);process.setgid(10001);process.setuid(10001);"
HARNESS = r"""
const fs=require('node:fs');
// Nạp theo tên gói để theo đúng `exports`; đường dẫn tuyệt đối bỏ qua trường đó.
const load=require('node:module').createRequire('/workspace/harness.cjs');
const request=JSON.parse(fs.readFileSync('/build/private/request.json','utf8'));
const {file,tool,nonce,profile}=request;
const report={nonce,visited:[],diagnostics:[],cases:[]};
async function main(){
 if(tool==='tsc'){
  const ts=load('typescript');
  const program=ts.createProgram([file],{strict:true,noEmit:true,target:ts.ScriptTarget.ES2022,
   module:ts.ModuleKind.NodeNext,moduleResolution:ts.ModuleResolutionKind.NodeNext,
   types:['node'],typeRoots:['/workspace/node_modules/@types'],skipLibCheck:true,
   ...(['nestjs','typeorm'].includes(profile)?{experimentalDecorators:true,emitDecoratorMetadata:true}:{})});
  report.visited=program.getSourceFiles().map(s=>s.fileName);
  report.diagnostics=ts.getPreEmitDiagnostics(program).map(d=>({id:'TS'+d.code,file:d.file?.fileName||null}));
 }else if(tool==='vue-tsc'){
  const {spawnSync}=require('node:child_process');
  const config={compilerOptions:{strict:true,noEmit:true,target:'ES2022',module:'NodeNext',
   moduleResolution:'NodeNext',skipLibCheck:true,types:['node'],typeRoots:['/workspace/node_modules/@types']},vueCompilerOptions:{globalTypesPath:'/build/private/vue-global.d.ts'},files:[file]};
  fs.writeFileSync('/build/private/tsconfig.json',JSON.stringify(config));
  const r=spawnSync(process.execPath,['/workspace/node_modules/vue-tsc/bin/vue-tsc.js',
   '-p','/build/private/tsconfig.json','--pretty','false'],{cwd:'/workspace',encoding:'utf8'});
  if(r.error||r.signal||![0,2].includes(r.status)||r.stderr)throw Error();
  const lines=r.stdout.trimEnd().split('\n').filter(Boolean);
  if((r.status===0)!==(lines.length===0))throw Error();
  for(const [i,line] of lines.entries()){
   // Thông báo dài có dòng giải thích thụt vào, đi sau dòng mang mã lỗi.
   if(i>0&&/^ {2,}\S/.test(line))continue;
   const m=/^(.+)\(\d+,\d+\): error (TS\d+): .+$/.exec(line);
   if(!m)throw Error();
   report.diagnostics.push({id:m[2],file:require('node:path').resolve('/workspace',m[1])});
  }
  report.visited=[file];
 }else if(tool==='eslint'){
  const {ESLint}=load('eslint');
  const plugins={};const hookRules={};
  if(fs.existsSync('/workspace/node_modules/eslint-plugin-react-hooks')){
   plugins['react-hooks']=load('eslint-plugin-react-hooks');
   hookRules['react-hooks/exhaustive-deps']='error';hookRules['react-hooks/rules-of-hooks']='error';
  }
  if(profile==='playwright'||profile==='jest')plugins[profile]=load('eslint-plugin-'+profile);
  const rules=JSON.parse(fs.readFileSync('/skills/rules.json','utf8'));
  for(const k of Object.keys(rules))
   if((k.startsWith('playwright/')&&!plugins.playwright)||
      (k.startsWith('jest/')&&!plugins.jest))delete rules[k];
  if(!plugins['react-hooks'])for(const k of Object.keys(rules))
   if(k.startsWith('react-hooks/'))delete rules[k];
  const linter=new ESLint({cwd:'/workspace',overrideConfigFile:true,
   overrideConfig:[{files:['**/*.{js,mjs,cjs,ts,tsx}'],
   languageOptions:{parser:load('typescript-eslint').parser},
   linterOptions:{noInlineConfig:true},plugins,rules}]});
  const results=await linter.lintFiles([file]);
  report.visited=results.filter(r=>!r.messages.some(m=>m.fatal)).map(r=>r.filePath);
  report.diagnostics=results.flatMap(r=>r.messages.map(m=>({id:m.ruleId||'syntax',file:r.filePath})));
 }else if(tool==='node-check'){
  const {spawnSync}=require('node:child_process');
  const result=spawnSync(process.execPath,['--check',file]);
  report.visited=[file];
  if(result.status!==0)report.diagnostics=[{id:result.status===1&&!result.signal&&!result.error?'node-syntax':'tool_failed',file}];
 }else{
  const {run}=require('node:test');
  const execArgv=['--require=/skills/drop.cjs'];
  if(['nestjs','react','vue','typeorm'].includes(profile))execArgv.push('--import=/skills/loader.mjs');
  for await(const event of run({files:[file],concurrency:1,execArgv})){
   if(event.type==='test:pass'||event.type==='test:fail'){
    const d=event.data;
    if(d.details?.error?.failureType==='subtestsFailed')continue;
    if(d.name===file||d.name.endsWith('/'+file.split('/').pop()))continue;
    report.cases.push({id:d.name,status:event.type==='test:pass'?'passed':'failed',
      assertion:d.details?.error?.cause?.code==='ERR_ASSERTION'||d.details?.error?.code==='ERR_ASSERTION'});
   }
  }
  if(report.cases.length)report.visited=[file];
 }
 fs.writeFileSync('/build/private/'+nonce+'.json',JSON.stringify(report),{flag:'wx',mode:0o600});
}
main().catch(()=>process.exitCode=70);
"""
CONFIG = {
    "cargo-test": ("cargo", "test", "--offline", "--frozen", "--no-run", "--message-format=json"),
    "rustc": ("cargo", "check", "--offline", "--frozen", "--message-format=json"),
    "ruff": ("python", "-I", "-S", "/skills/python-harness.py"),
    "pytest": ("python", "-I", "-S", "/skills/python-harness.py"),
    "tsc": ("node", "/skills/harness.cjs"),
    "vue-tsc": ("node", "/skills/harness.cjs"),
    "eslint": ("node", "/skills/harness.cjs"),
    "node": ("node", "/skills/harness.cjs"),
    "node-check": ("node", "/skills/harness.cjs"),
    "psql": (
        "psql",
        "-X",
        "-U",
        "sample",
        "-d",
        "aegisflow_test",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "VERBOSITY=sqlstate",
    ),
}


class Rejected(ValueError):
    pass


def safe_name(name: str) -> str:
    if (
        not name
        or name.startswith("/")
        or re.search(r"[\\\x00-\x1f\x7f]", name)
        or any(p in ("", ".", "..", ".git") or p.startswith(".env") for p in name.split("/"))
    ):
        raise Rejected("sample_path")
    return name


def tree_digest(root: Path) -> str:
    records = []
    for file in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix().encode()):
        if file.is_symlink():
            raise Rejected("tool_path")
        if file.is_file():
            records.append(
                file.relative_to(root).as_posix().encode() + b"\0" + sha(file.read_bytes()).encode() + b"\n"
            )
    return sha(b"".join(records))


def copy_tools(
    source: Path, target: Path, packages: Mapping[str, str], *, stop: Callable[[], bool] = lambda: False
) -> tuple[dict[str, str], str]:
    source = source.resolve()
    if any(
        p in (".claude", ".codex", ".gemini", ".agy-profiles", ".ssh") or p.startswith(".env")
        for p in source.parts
    ):
        raise Rejected("tool_path")
    target.mkdir(parents=True, exist_ok=True)
    versions: dict[str, str] = {}
    pending: list[tuple[Path, str | None]] = [
        (source / safe_name(name), version) for name, version in packages.items()
    ]
    seen: set[Path] = set()
    while pending:
        if stop():
            raise InterruptedError()
        package, expected = pending.pop()
        relative = package.relative_to(source)
        real = package.resolve()
        if not real.is_relative_to(source) or not (real / "package.json").is_file():
            raise Rejected("tool_missing")
        metadata = json.loads((real / "package.json").read_bytes())
        version = metadata.get("version")
        if not isinstance(version, str) or expected is not None and version != expected:
            raise Rejected("tool_version")
        versions[relative.as_posix()] = version
        if package in seen:
            continue
        seen.add(package)
        for file in real.rglob("*"):
            if stop():
                raise InterruptedError()
            rel = file.relative_to(real)
            if "node_modules" in rel.parts or any(
                p.startswith(".env") or p in (".npmrc", ".git") for p in rel.parts
            ):
                continue
            resolved = file.resolve()
            if not resolved.is_relative_to(source):
                raise Rejected("tool_path")
            if resolved.is_file():
                dest = target / relative / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(resolved.read_bytes())
                dest.chmod(stat.S_IMODE(resolved.stat().st_mode) & 0o755)
            elif not resolved.is_dir():
                raise Rejected("tool_path")
        for kind in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in metadata.get(kind, {}):
                safe_name(name)
                candidates = (
                    package / "node_modules" / name,
                    *(p / "node_modules" / name for p in package.parents if p.is_relative_to(source)),
                    source / name,
                )
                dep = next((p for p in candidates if (p / "package.json").is_file()), None)
                if dep is None:
                    if kind == "dependencies":
                        raise Rejected("tool_missing")
                else:
                    pending.append((dep, None))
    return versions, tree_digest(target)


PROJECT = r"""
const fs=require('node:fs'),cp=require('node:child_process');
if(process.argv[2]!=='worker'){
 const request=JSON.parse(fs.readFileSync('/build/private/request.json','utf8'));
 const {nonce,...input}=request;
 const r=cp.spawnSync(process.execPath,['/skills/project.cjs','worker'],{
  input:JSON.stringify(input),encoding:'utf8',maxBuffer:8*1024*1024});
 if(r.status!==0||r.signal)process.exit(70);
 const diagnostics=JSON.parse(r.stdout);
 fs.writeFileSync('/build/private/'+nonce+'.json',JSON.stringify({nonce,diagnostics}),{flag:'wx',mode:0o600});
}else{
 process.setgroups([]);process.setgid(10001);process.setuid(10001);
 const request=JSON.parse(fs.readFileSync(0,'utf8'));
 const load=require('node:module').createRequire('/skills/project.cjs');
 async function main(){
  const diagnostics=[];
  if(request.tool==='eslint'){
   const plugins={};
   if(Object.keys(request.rules).some(k=>k.startsWith('react-hooks/')))
    plugins['react-hooks']=load('eslint-plugin-react-hooks');
   for(const name of ['playwright','jest'])
    if(Object.keys(request.rules).some(k=>k.startsWith(name+'/')))
     plugins[name]=load('eslint-plugin-'+name);
   const linter=new (load('eslint').ESLint)({cwd:'/workspace',overrideConfigFile:true,
    ignore:false,overrideConfig:[{files:['**/*.{js,mjs,cjs,jsx,ts,tsx,mts,cts}'],
     languageOptions:{parser:load('typescript-eslint').parser},plugins,rules:request.rules,
     linterOptions:{noInlineConfig:true,reportUnusedDisableDirectives:'off'}}]});
   for(const file of request.files){
    const results=await linter.lintText(fs.readFileSync('/workspace/'+file,'utf8'),
     {filePath:'/workspace/'+file});
    for(const r of results)for(const m of r.messages){
     if(m.ruleId===null&&!m.fatal)continue;
     diagnostics.push({rule_id:m.ruleId||'syntax',path:file,line:m.line??null});
    }
   }
  }else{
   for(const file of request.files){
    const opts={encoding:'utf8',maxBuffer:1048576};
    let r=cp.spawnSync(process.execPath,['--check','/workspace/'+file],opts);
    // Node trả 0 mà không phân tích file .js có cú pháp ESM; kiểm lại theo từng kiểu module.
    if(r.status===0&&file.endsWith('.js')){
     const input=fs.readFileSync('/workspace/'+file);
     const parse=type=>cp.spawnSync(process.execPath,['--input-type='+type,'--check','-'],{...opts,input});
     if(parse('commonjs').status!==0)r=parse('module');
    }
    if(r.status===1&&!r.signal&&!r.error){
     const match=/:(\d+)\r?\n/.exec(r.stderr);
     if(!match)throw Error();
     diagnostics.push({rule_id:'node-syntax',path:file,line:Number(match[1])});
    }else if(r.status!==0||r.signal||r.error)throw Error();
   }
  }
  process.stdout.write(JSON.stringify(diagnostics));
 }
 main().catch(()=>process.exitCode=70);
}
"""
