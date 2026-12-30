Đã kiểm chứng: Node.js 22.23.5.

### Chờ pipeline hoàn tất
Từ: 15.0.0. Nguồn: [1]
```js good
import { pipeline } from 'node:stream/promises';
export async function run(a, b) { await pipeline(a, b); }
```
```js old
import { pipeline } from 'node:stream';
export async function run(a, b) { await pipeline(a, b); }
```
Công cụ báo: ERR_INVALID_ARG_TYPE khi chạy (thiếu callback).

### Bắt lỗi của listener async
Từ: 13.4.0. Nguồn: [2]
```js good
import { EventEmitter } from 'node:events';
export function run(job, work, onError) {
  const bus = new EventEmitter({ captureRejections: true });
  bus.on('error', onError);
  bus.on('job', work);
  bus.emit('job', job);
}
```
```js old
import { EventEmitter } from 'node:events';
export function run(job, work, onError) {
  const bus = new EventEmitter();
  bus.on('job', work);
  try { bus.emit('job', job); } catch (error) { onError(error); }
}
```
Công cụ báo: không, vì emit không chờ promise; lỗi thành unhandledRejection và làm dừng tiến trình.

### Nhận nhiều sự kiện liên tiếp
Từ: 13.6.0. Nguồn: [3]
```js good
import { on } from 'node:events';
export async function run(bus, count, signal) {
  const got = [];
  for await (const [value] of on(bus, 'x', { signal })) {
    got.push(value);
    if (got.length === count) break;
  }
  return got;
}
```
```js old
import { once } from 'node:events';
export async function run(bus, count, signal) {
  const got = [];
  while (got.length < count) got.push((await once(bus, 'x', { signal }))[0]);
  return got;
}
```
Công cụ báo: không, vì sự kiện phát giữa hai lượt once bị mất.

### Đặt hạn cho fetch
Từ: 20.3.0. Nguồn: [4]
```js good
export function run(url, parent, ms) {
  return fetch(url, { signal: AbortSignal.any([parent, AbortSignal.timeout(ms)]) });
}
```
```js old
import { setTimeout as wait } from 'node:timers/promises';
export function run(url, parent, ms) {
  return Promise.race([fetch(url, { signal: parent }), wait(ms).then(() => { throw new Error('timeout'); })]);
}
```
Công cụ báo: không, vì race chỉ bỏ kết quả, request vẫn chạy. fetch cũng bỏ qua tùy chọn `timeout`.

## Nguồn
[1] https://nodejs.org/download/release/v22.24.0/docs/api/stream.html#streams-promises-api
[2] https://nodejs.org/download/release/v22.24.0/docs/api/events.html#capture-rejections-of-promises
[3] https://nodejs.org/download/release/v22.24.0/docs/api/events.html#eventsonemitter-eventname-options
[4] https://nodejs.org/download/release/v22.24.0/docs/api/globals.html#static-method-abortsignalanysignals
