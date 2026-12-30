Next.js 16.4.6; React 19.3.1; TypeScript 5.9.3.

### Đọc cookie
Từ: 15. Nguồn: [1]
```tsx good
import { cookies } from 'next/headers';
export async function theme() { return (await cookies()).get('theme'); }
```
```tsx old
import { cookies } from 'next/headers';
export async function theme() { return cookies().get('theme'); }
```
Công cụ báo: TS2339

### Đọc header
Từ: 15. Nguồn: [1]
```tsx good
import { headers } from 'next/headers';
export async function agent() { return (await headers()).get('user-agent'); }
```
```tsx old
import { headers } from 'next/headers';
export async function agent() { return headers().get('user-agent'); }
```
Công cụ báo: TS2339

### Làm mới tag
Từ: 16. Nguồn: [3]
```tsx good
import { revalidateTag } from 'next/cache';
export function invalidate() { revalidateTag('catalog', 'max'); }
```
```tsx old
import { revalidateTag } from 'next/cache';
export function invalidate() { revalidateTag('catalog'); }
```
Công cụ báo: TS2554

### Khai báo proxy.ts
Từ: 16. Nguồn: [1]
```tsx good
import { NextResponse as R } from 'next/server';
export function proxy() { return R.next(); }
```
```tsx old
import { NextResponse as R } from 'next/server';
export function middleware() { return R.next(); }
```
Công cụ báo: không, vì tsc không xét tên file.

### Refetch lỗi
Từ: 16.4.6. Nguồn: [5]
```tsx good
'use client';
export default function ErrorPage({ retry }: { retry: () => void }) {
  return <button onClick={retry}>Thử lại</button>;
}
```
```tsx old
'use client';
export default function ErrorPage({ reset }: { reset: () => void }) {
  return <button onClick={reset}>Thử lại</button>;
}
```
Công cụ báo: không, vì reset hợp lệ nhưng không refetch.

### Cache fetch
Từ: 15. Nguồn: [6]
```tsx good
export function load() {
  return fetch('https://example.com/items', { cache: 'force-cache' });
}
```
```tsx old
export function load() {
  return fetch('https://example.com/items');
}
```
Công cụ báo: không, vì mặc định không cache fetch.

### Route Handler
Từ: 13. Nguồn: [7]
```tsx good
export async function GET() { return Response.json({ ok: true }); }
```
```tsx old
export default function handler() { return Response.json({ ok: true }); }
```
Công cụ báo: không, vì tsc không xét export route.ts.

## Nguồn
[1]: https://nextjs.org/docs/app/guides/upgrading/version-16
[3]: https://nextjs.org/docs/app/api-reference/functions/revalidateTag
[5]: https://nextjs.org/docs/app/api-reference/file-conventions/error
[6]: https://nextjs.org/docs/app/api-reference/functions/fetch
[7]: https://nextjs.org/docs/app/api-reference/file-conventions/route
