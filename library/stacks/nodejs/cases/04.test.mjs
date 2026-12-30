// library-expected: bounded-buffer
import test from 'node:test';
import assert from 'node:assert/strict';
import { Writable } from 'node:stream';
import { writeRecords } from '../sample.mjs';

test('bounded-buffer', async () => {
  const received = [];
  let peak = 0;
  const sink = new Writable({
    highWaterMark: 1,
    write(chunk, encoding, done) {
      received.push(chunk.toString());
      setImmediate(done);
    },
  });
  const write = sink.write.bind(sink);
  sink.write = (...args) => {
    const ready = write(...args);
    peak = Math.max(peak, sink.writableLength);
    return ready;
  };
  await writeRecords(sink, ['a', 'b', 'c']);
  assert.equal(peak, 1);
  assert.deepEqual(received, ['a', 'b', 'c']);
});
