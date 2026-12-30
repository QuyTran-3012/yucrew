# Cú pháp

Jest 30.5.2, Node 22.23.5; mỗi fragment chạy trong `test('case', async () => { ... })`.

### Matcher đã gọi
Từ: 30.0. Nguồn: [1].
```js good
const f = jest.fn(); f(); expect(f).toHaveBeenCalled();
```
```js old
const f = jest.fn(); f(); expect(f).toBeCalled();
```
Công cụ báo: TypeError: toBeCalled is not a function.

### Số lần gọi
Từ: 30.0. Nguồn: [1].
```js good
const f = jest.fn(); f(); expect(f).toHaveBeenCalledTimes(1);
```
```js old
const f = jest.fn(); f(); expect(f).toBeCalledTimes(1);
```
Công cụ báo: TypeError: toBeCalledTimes is not a function.

### Hàm đã trả về
Từ: 30.0. Nguồn: [1].
```js good
const f = jest.fn(() => 8); f(); expect(f).toHaveReturned();
```
```js old
const f = jest.fn(() => 8); f(); expect(f).toReturn();
```
Công cụ báo: TypeError: toReturn is not a function.

### Mock module
Từ: 30.0. Nguồn: [1].
```js good
expect(jest.createMockFromModule('node:path').join).toBeDefined();
```
```js old
expect(jest.genMockFromModule('node:path').join).toBeDefined();
```
Công cụ báo: TypeError: jest.genMockFromModule is not a function.

### Bọc hàm ném lỗi
Từ: 30.5. Nguồn: [2].
```js good
expect(() => { throw Error('offline'); }).toThrow('offline');
```
```js old
expect((() => { throw Error('offline'); })()).toThrow('offline');
```
Công cụ báo: Error: offline thoát trước matcher.

### Chờ giá trị promise
Từ: 30.5. Nguồn: [3].
```js good
await expect(Promise.resolve(4)).resolves.toBe(4);
```
```js old
expect(Promise.resolve(4)).toBe(4);
```
Công cụ báo: Expected: 4, Received: Promise {}.

### Kiểu mock không tạo mock
Từ: 30.5. Nguồn: [4].
```js good
const f = jest.fn(() => 1); jest.mocked(f).mockReturnValue(2); expect(f()).toBe(2);
```
```js old
const f = () => 1; jest.mocked(f).mockReturnValue(2);
```
Công cụ báo: TypeError: mockReturnValue is not a function.

### Giữ implementation
Từ: 30.5. Nguồn: [4].
```js good
const f = jest.fn(() => 8); f.mockClear(); expect(f()).toBe(8);
```
```js old
const f = jest.fn(() => 8); f.mockReset(); expect(f()).toBe(8);
```
Công cụ báo: Expected: 8, Received: undefined.

## Nguồn
[1] https://jestjs.io/docs/upgrading-to-jest30
[2] https://jestjs.io/docs/expect#tothrowerror
[3] https://jestjs.io/docs/expect#resolves
[4] https://jestjs.io/docs/mock-function-api
Truy cập: 2026-12-28.
