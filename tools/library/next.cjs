const fs = require('node:fs');
const { spawn, spawnSync } = require('node:child_process');
const net = require('node:net');
const { run } = require('node:test');
const request = JSON.parse(fs.readFileSync('/build/private/request.json', 'utf8'));
const report = { nonce: request.nonce, visited: [], diagnostics: [], cases: [], phase: 'build_failed', slugs: [] };
const env = { ...process.env, HOME: '/tmp', NEXT_TELEMETRY_DISABLED: '1' };
const opts = { cwd: '/build/app', env, uid: 10001, gid: 10001, encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 };
const next = '/build/app/node_modules/next/dist/bin/next';
async function main() {
  const build = spawnSync(process.execPath, [next, 'build'], opts);
  if (build.status !== 0) {
    const matches = (String(build.stdout) + '\n' + String(build.stderr)).match(/https:\/\/nextjs\.org\/docs\/messages\/[a-z0-9-]+/g) || [];
    report.slugs = [...new Set(matches.map(x => x.split('/').pop()))];
    return;
  }
  report.phase = 'server_failed';
  const port = await new Promise((resolve, reject) => {
    const socket = net.createServer(); socket.on('error', reject);
    socket.listen(0, '127.0.0.1', () => { const port = socket.address().port; socket.close(() => resolve(port)); });
  });
  const server = spawn(process.execPath, [next, 'start', '-H', '127.0.0.1', '-p', String(port)], { ...opts, stdio: 'ignore' });
  try {
    const url = `http://127.0.0.1:${port}`;
    const deadline = Date.now() + 20000;
    let ready = false;
    while (Date.now() < deadline && server.exitCode === null) {
      try { await fetch(url); ready = true; break; } catch { await new Promise(r => setTimeout(r, 100)); }
    }
    if (!ready) return;
    report.phase = 'test';
    process.env.AEGIS_BASE_URL = url;
    if (request.browser) process.env.PLAYWRIGHT_BROWSERS_PATH = '/browser';
    for await (const event of run({ files: [request.file], concurrency: 1, execArgv: ['--require=/skills/drop.cjs'] })) {
      if (event.type !== 'test:pass' && event.type !== 'test:fail') continue;
      const d = event.data;
      if (d.details?.error?.failureType === 'subtestsFailed' || d.name === request.file || d.name.endsWith('/' + request.file.split('/').pop())) continue;
      report.cases.push({ id: d.name, status: event.type === 'test:pass' ? 'passed' : 'failed', assertion: d.details?.error?.cause?.code === 'ERR_ASSERTION' || d.details?.error?.code === 'ERR_ASSERTION' });
    }
    if (report.cases.length) report.visited = [request.file];
  } finally { server.kill('SIGKILL'); }
}
main().then(() => fs.writeFileSync('/build/private/' + request.nonce + '.json', JSON.stringify(report), { flag: 'wx', mode: 0o600 })).catch(() => { process.exitCode = 70; });
