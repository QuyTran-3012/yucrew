// library-expected: cases/03.test.mjs::records-survive
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';

const serverCode = `
const http = require('node:http');
const records = new Set();
let seeded = false;
let cleaned = false;
const waiting = [];
function release() {
  for (const entry of waiting.splice(0)) {
    if (entry.ready()) entry.response.end('ok');
    else waiting.push(entry);
  }
}
http.createServer((request, response) => {
  const url = new URL(request.url, 'http://localhost');
  const space = url.searchParams.get('space');
  if (url.pathname === '/seed') {
    records.add(space);
    seeded = true;
    release();
    response.end('ok');
  } else if (url.pathname === '/cleanup') {
    records.delete(space);
    cleaned = true;
    release();
    response.end('ok');
  } else if (url.pathname === '/seeded' || url.pathname === '/cleaned') {
    const ready = () => url.pathname === '/seeded' ? seeded : cleaned;
    if (ready()) response.end('ok');
    else waiting.push({ ready, response });
  } else if (url.pathname === '/record') {
    response.end(records.has(space) ? 'present' : 'missing');
  } else {
    response.writeHead(404).end();
  }
}).listen(0, '127.0.0.1', function () {
  console.log(this.address().port);
});
`;

test('cases/03.test.mjs::records-survive', async () => {
  const server = spawn(process.execPath, ['-e', serverCode], { stdio: ['ignore', 'pipe', 'inherit'] });
  try {
    const [chunk] = await once(server.stdout, 'data');
    const run = spawnSync(process.execPath, ['node_modules/@playwright/test/cli.js', 'test'], {
      encoding: 'utf8',
      env: { ...process.env, SAMPLE_PORT: String(chunk).trim() },
    });
    assert.equal(run.status, 0, 'both records survive');
  } finally {
    server.kill();
  }
});
