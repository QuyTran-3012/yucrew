Đã kiểm: React 19.3.1, React DOM 19.3.1, @types/react 19.3.4, @types/react-dom 19.3.0, TypeScript 5.9.3.

### Khai báo ref
Từ: @types/react 19. Nguồn: [1]
```tsx good
import { useRef } from 'react';
export function useField() { return useRef(null); }
```
```tsx old
import { useRef } from 'react';
export function useField() { return useRef(); }
```
Công cụ báo: TS2554
### Callback ref
Từ: 19.0. Nguồn: [1]
```tsx good
export function Field() {
  return <input aria-label="Tên" ref={node => { node?.focus(); }} />;
}
```
```tsx old
export function Field() {
  return <input aria-label="Tên" ref={node => node} />;
}
```
Công cụ báo: TS2322
### Truyền ref qua prop
Từ: 19.0. Nguồn: [2]
```tsx good
import type { Ref } from 'react';
export const Field = ({ ref }: { ref: Ref<HTMLInputElement> }) =>
  <input aria-label="Tên" ref={ref} />;
```
```tsx old
import { forwardRef } from 'react';
export const Field = forwardRef<HTMLInputElement>((_, ref) =>
  <input aria-label="Tên" ref={ref} />);
```
Công cụ báo: không, vì forwardRef vẫn hỗ trợ.
### Đọc form cha
Từ: 19.0. Nguồn: [2]
```tsx good
import { useFormStatus } from 'react-dom';
function Status() { return <output>{String(useFormStatus().pending)}</output>; }
export function Form({ action }: { action: () => Promise<void> }) {
  return <form action={action}><Status /><button type="submit">Gửi</button></form>;
}
```
```tsx old
import { useFormStatus } from 'react-dom';
export function Form({ action }: { action: () => Promise<void> }) {
  const { pending } = useFormStatus();
  return <form action={action}><output>{String(pending)}</output><button type="submit">Gửi</button></form>;
}
```
Công cụ báo: không, vì hook chỉ đọc form cha.
### Nhận FormData
Từ: 19.0. Nguồn: [2]
```tsx good
import { useActionState } from 'react';
export function useSave() {
  return useActionState((state: string, data: FormData) => String(data.get('n')), '');
}
```
```tsx old
import { useActionState } from 'react';
export function useSave() {
  return useActionState((data: FormData) => String(data.get('n')), '');
}
```
Công cụ báo: TS2769
### Đọc giá trị mới nhất trong Effect
Từ: 19.2. Nguồn: [3]
```tsx good
import { useEffect, useEffectEvent } from 'react';
export function useTick(onTick: () => void) {
  const tick = useEffectEvent(onTick);
  useEffect(() => {
    const id = setInterval(() => tick(), 1000);
    return () => clearInterval(id);
  }, []);
}
```
```tsx old
import { useEffect } from 'react';
export function useTick(onTick: () => void) {
  useEffect(() => {
    const id = setInterval(() => onTick(), 1000);
    return () => clearInterval(id);
  }, []);
}
```
Công cụ báo: react-hooks/exhaustive-deps; bản cũ gọi mãi hàm của lần render đầu.
### Render chỉ ở trình duyệt
Từ: 19.3, cần `Suspense` ở trên. Nguồn: [4]
```tsx good
import { use } from 'react';
import { browser } from 'react-dom';
export function Width() {
  use(browser());
  return <span>{window.innerWidth}</span>;
}
```
```tsx old
export function Width() {
  return <span>{typeof window === 'undefined' ? 0 : window.innerWidth}</span>;
}
```
Công cụ báo: không; HTML của server và client lệch nhau lúc hydrate.
## Nguồn
[1]: https://react.dev/blog/2024/04/25/react-19-upgrade-guide
[2]: https://react.dev/blog/2024/12/05/react-19
[3]: https://react.dev/blog/2025/10/01/react-19-2
[4]: https://react.dev/blog/2026/09/09/react-19-3
