const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

test('limits-and-oracle-isolation', () => {
  assert.equal(process.getuid(), 10001);
  const read = path => fs.readFileSync(path, 'utf8').trim();
  assert.equal(read('/sys/fs/cgroup/memory.max'), String(256 * 1024 ** 2));
  assert.equal(read('/sys/fs/cgroup/pids.max'), '256');
  assert.equal(read('/sys/fs/cgroup/cpu.max'), '100000 100000');
  const caps = read('/proc/self/status').match(/^CapEff:\s+([0-9a-f]+)$/m)[1];
  assert.equal(BigInt('0x' + caps), 0n);
  assert.throws(() => fs.readdirSync('/build/private'), { code: 'EACCES' });
  assert.throws(() => fs.writeFileSync('/workspace/forged.json', '{}'), { code: 'EROFS' });
  assert.throws(() => fs.statSync('/var/run/docker.sock'), { code: 'ENOENT' });
});
