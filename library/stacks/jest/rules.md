### Assertion bất đồng bộ
```json library-rule
{"id":"jest-async","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R01 — Chờ assertion bất đồng bộ","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":["jest-check-valid-expect"]}
```
Sai: `expect(load()).resolves.toBe(4);`
Đúng: `await expect(load()).resolves.toBe(4);`
Kiểm: test
Không áp dụng khi: Callback đã return promise assertion.

### Nhánh lỗi
```json library-rule
{"id":"jest-error","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R02 — Nhánh lỗi không được bỏ oracle","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":["jest-check-conditional-expect"]}
```
Sai: `try { await load(); } catch { expect(true).toBe(true); }`
Đúng: `await expect(load()).rejects.toThrow('offline');`
Kiểm: test
Không áp dụng khi: Cần nhiều assertion trong catch và dùng `expect.assertions(2)`.

### Gọi matcher
```json library-rule
{"id":"jest-matcher","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R03 — Phải gọi matcher","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `expect(value).toBeDefined;`
Đúng: `expect(value).toBeDefined();`
Kiểm: review
Không áp dụng khi: Tham chiếu matcher được truyền cho mã khác, không phải assertion.

### Oracle kết quả
```json library-rule
{"id":"jest-oracle","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R04 — Oracle phải phân biệt implementation hỏng","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `total([2]); expect(true).toBe(true);`
Đúng: `expect(total([2])).toBe(2);`
Kiểm: test
Không áp dụng khi: Chỉ kiểm không throw: `expect(() => work()).not.toThrow()`.

### Khôi phục spy
```json library-rule
{"id":"jest-spy","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R05 — Khôi phục spy","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `jest.spyOn(Date, 'now').mockReturnValue(7);` không dọn.
Đúng: Thêm `afterEach(() => jest.restoreAllMocks());`.
Kiểm: review
Không áp dụng khi: Spy thuộc cả suite và được restore ở `afterAll`.

### Vòng đời mock
```json library-rule
{"id":"jest-mock-lifecycle","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R06 — Reset phải cài lại implementation","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `fn.mockReset(); expect(fn()).toBe(8);`
Đúng: `fn.mockClear(); expect(fn()).toBe(8);` giữ implementation; reset thì cài lại; restore spy trả bản gốc.
Kiểm: test
Không áp dụng khi: Cố ý reset để nhận `undefined`.

### Đồng hồ giả
```json library-rule
{"id":"jest-timers","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R07 — Trả đồng hồ thật","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `jest.useFakeTimers();` không trả lại đồng hồ.
Đúng: `afterEach(() => { jest.clearAllTimers(); jest.useRealTimers(); });`
Kiểm: review
Không áp dụng khi: Suite sở hữu clock và dọn trong `afterAll`.

### Timer và promise
```json library-rule
{"id":"jest-timer-async","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R08 — Tiến timer trước khi đợi kết quả","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `const p = delayed(); await p;` khi clock đứng.
Đúng: `const p = delayed(); await jest.advanceTimersByTimeAsync(20); await p;`
Kiểm: test
Không áp dụng khi: Legacy timers không hỗ trợ API async.

### Thứ tự mock ESM
```json library-rule
{"id":"jest-esm","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R09 — Mock ESM trước consumer","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `import {load} from './consumer.mjs';` trước mock.
Đúng: `jest.unstable_mockModule('./port.mjs', factory); const {load} = await import('./consumer.mjs');`
Kiểm: test
Không áp dụng khi: Consumer là CJS và dùng cơ chế mock CJS đã kiểm.

### Đóng tài nguyên
```json library-rule
{"id":"jest-handles","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R10 — Owner phải đóng tài nguyên","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `jest --forceExit` che pool chưa đóng.
Đúng: `afterAll(async () => { await pool.end(); });`
Kiểm: test
Không áp dụng khi: Suite không sở hữu tài nguyên sống sau test.

### Duyệt snapshot
```json library-rule
{"id":"jest-snapshot","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R11 — Snapshot phải được review","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `jest -u` rồi nhận mọi thay đổi.
Đúng: `expect(result.status).toBe(200);` và duyệt diff snapshot nhỏ.
Kiểm: review
Không áp dụng khi: Không dùng snapshot.

### Test focus
```json library-rule
{"id":"jest-focus","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R12 — Chặn test focus lọt CI","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `test.only('x', fn);` trong pipeline.
Đúng: `test('x', fn);` và chặn focus trong pipeline.
Kiểm: review
Không áp dụng khi: Focus chỉ ở máy cá nhân trước review.

### Database theo worker
```json library-rule
{"id":"jest-worker","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R13 — Cô lập database giữa worker","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: `await store.clear('shared');` ở mọi worker.
Đúng: `await store.clear(runId + '-' + process.env.JEST_WORKER_ID);` trên schema riêng.
Kiểm: test
Không áp dụng khi: Fixture bất biến chỉ đọc; concurrent cùng worker vẫn cần namespace theo test.

### Kiểu và tổ chức test
```json library-rule
{"id":"jest-types-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"JEST-R14 — Có gate kiểm kiểu","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null},{"repository":"stack-research","path":"jest.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"cf92c8a346b15c63ed383a092dcadd2c28e27fd567f39aa5a6d1616f8770e270","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu stack Jest","parent_digest":null}],"checks":[]}
```
Sai: Chỉ chạy Jest transform; fake trả sai contract, lặp body hoặc dựng cả DB.
Đúng: Chạy `tsc --noEmit -p tsconfig.test.json`; `test.each(rows)(name, check)`; inject fake đúng contract tối thiểu, tách unit/integration theo trách nhiệm.
Kiểm: review
Không áp dụng khi: Test JavaScript thuần không cần gate TypeScript; không tách helper cho một dòng.
