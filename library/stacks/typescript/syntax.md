Đã kiểm: TypeScript 5.9.3, Node 22.23.5.

### Giữ literal khi kiểm cấu hình
Từ: 4.9. Nguồn: [1]
```ts good
const config = { mode: "fast" } satisfies { mode: "fast" | "slow" };
export const mode: "fast" = config.mode;
```
```ts old
const config: { mode: string } = { mode: "fast" };
export const mode: "fast" = config.mode;
```
Công cụ báo: TS2322

### Import thứ chỉ dùng làm kiểu
Từ: 5.0, với `verbatimModuleSyntax`. Nguồn: [2]
```ts good
import type { PathLike } from "node:fs";
export const open = (path: PathLike): string => String(path);
```
```ts old
import { PathLike } from "node:fs";
export const open = (path: PathLike): string => String(path);
```
Công cụ báo: TS1484

### Khai báo cleanup bằng using
Từ: 5.2; Node 22 chưa hiểu `using`, phải biên dịch xuống ES2022. Nguồn: [3]
```ts good
using resource = { [Symbol.dispose]() {} };
export {};
```
```ts old
using resource = { close() {} };
export {};
```
Công cụ báo: TS2850

### Khai báo object khi Node xóa kiểu
Từ: 5.8, với `erasableSyntaxOnly`. Nguồn: [4]
```ts good
export const State = { ready: "ready" } as const;
```
```ts old
export enum State { ready = "ready" }
```
Công cụ báo: TS1294

### Kiểm thuộc tính riêng
Từ: ES2022. Nguồn: [5]
```ts good
const row = Object.create({ id: "inherited" }) as object;
export const hasId = Object.hasOwn(row, "id");
```
```ts old
const row = Object.create({ id: "inherited" }) as object;
export const hasId = "id" in row;
```
Công cụ báo: không, vì `in` nhận cả prototype.

### Thu hẹp kiểu trước khi kiểm số
Từ: 5.5. Nguồn: [6]
```ts good
export function label(value: string | number): string {
  if (typeof value === "number") return String(value);
  return value.toUpperCase();
}
```
```ts old
function isSmall(value: string | number): value is number {
  return typeof value === "number" && value < 10;
}
export function label(value: string | number): string {
  if (isSmall(value)) return String(value);
  return value.toUpperCase();
}
```
Công cụ báo: không, vì predicate tường minh có thể sai ở nhánh false.

## Nguồn
[1]: https://www.typescriptlang.org/docs/handbook/release-notes/typescript-4-9.html
[2]: https://www.typescriptlang.org/docs/handbook/modules/reference.html
[3]: https://www.typescriptlang.org/docs/handbook/release-notes/typescript-5-2.html
[4]: https://www.typescriptlang.org/tsconfig/erasableSyntaxOnly.html
[5]: https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Object/hasOwn
[6]: https://www.typescriptlang.org/docs/handbook/release-notes/typescript-5-5.html
