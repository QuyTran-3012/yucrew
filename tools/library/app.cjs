const fs = require('node:fs');
const { spawnSync } = require('node:child_process');
const { run } = require('node:test');
const request = JSON.parse(fs.readFileSync('/build/private/request.json', 'utf8'));
const report = { nonce: request.nonce, visited: [], diagnostics: [], cases: [], phase: 'generate_failed', slugs: [] };
const env = { ...process.env, HOME: '/tmp', ...request.env };
const opts = { cwd: '/build/app', env, uid: 10001, gid: 10001, encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 };
async function main() {
  const prepare = spawnSync(process.execPath, ['-e', 'const fs=require("node:fs");for(const [p,c] of Object.entries(JSON.parse(process.argv[1])))fs.writeFileSync(p,c)', JSON.stringify(request.fixed)], opts);
  if (prepare.status !== 0) return;
  if (request.prepare.length && spawnSync(process.execPath, request.prepare, opts).status !== 0) return;
  report.phase = 'test';
  process.chdir('/build/app');
  Object.assign(process.env, env);
  for await (const event of run({ files: [request.file], concurrency: 1, execArgv: ['--require=/skills/drop.cjs'] })) {
    if (event.type !== 'test:pass' && event.type !== 'test:fail') continue;
    const d = event.data;
    if (d.details?.error?.failureType === 'subtestsFailed' || d.name === request.file || d.name.endsWith('/' + request.file.split('/').pop())) continue;
    report.cases.push({ id: d.name, status: event.type === 'test:pass' ? 'passed' : 'failed', assertion: d.details?.error?.cause?.code === 'ERR_ASSERTION' || d.details?.error?.code === 'ERR_ASSERTION' });
  }
  if (report.cases.length) report.visited = [request.file];
}
main().then(() => fs.writeFileSync('/build/private/' + request.nonce + '.json', JSON.stringify(report), { flag: 'wx', mode: 0o600 })).catch(() => { process.exitCode = 70; });
