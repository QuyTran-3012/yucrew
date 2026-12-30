// library-expected: export-atomic
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Transform } from 'node:stream';
import { exportFile } from '../src/adapters/{{name}}-export.mjs';
test('export-atomic', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'export-'));
  try {
    const source = join(dir, 'source'), target = join(dir, 'target');
    await writeFile(source, 'new'); await writeFile(target, 'old');
    const broken = new Transform({ transform(c, e, cb) { cb(new Error('broken')); } });
    await assert.rejects(exportFile(source, target, { transform: broken }), /broken/);
    assert.equal(await readFile(target, 'utf8'), 'old', 'failure preserves target');
    assert.deepEqual((await readdir(dir)).sort(), ['source', 'target'], 'failure removes staging');
    const controller = new AbortController();
    const cancel = new Transform({ transform(c, e, cb) { controller.abort(); cb(null, c); } });
    await assert.rejects(exportFile(source, target, { signal: controller.signal, transform: cancel }));
    assert.equal(await readFile(target, 'utf8'), 'old', 'cancel preserves target');
    assert.deepEqual((await readdir(dir)).sort(), ['source', 'target']);
    await exportFile(source, target);
    assert.equal(await readFile(target, 'utf8'), 'new');
  } finally { await rm(dir, { recursive: true, force: true }); }
});
