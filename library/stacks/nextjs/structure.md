## Quy ước Next.js

Trong `app/`, `catalog/[slug]/page.tsx` tạo UI cho `/catalog/:slug`. `layout.tsx` bọc các segment con; root layout phải trả `<html><body>{children}</body></html>`. `loading.tsx` là UI chờ; `error.tsx` bắt lỗi con, là Client Component; `not-found.tsx` hiện khi thiếu. `route.ts` xuất các hàm HTTP và không cùng segment với `page.tsx`. [1]

`app/(site)/catalog/page.tsx` tạo `/catalog`; không đặt hai page cùng URL ở hai nhóm. `_components/` không tạo route, không bảo vệ dữ liệu. [1]

## Quy ước thư viện

Theo project; nếu chưa có, đặt UI riêng route tại `app/catalog/_components/`; đặt Client Component trong file `filter.tsx` đầu file có `'use client'`. Server Action ở `features/catalog/actions.ts` có `'use server'`, export hàm async. DAL ở `server/catalog.ts` có `import 'server-only';`. [2]

Chiều import: `app` → `features` → `server`; server không import page. Client import contract thuần hoặc Action từ module `'use server'`, không import DAL; server có thể import Client Component. [2]

Giữ một file khi UI và dữ liệu đơn giản cùng môi trường. Tách khi phần tương tác cần client, dữ liệu cần server-only, hoặc cần test riêng; chuyển contract vào `shared/` khi hai feature dùng.

[1]: https://nextjs.org/docs/app/getting-started/project-structure
[2]: https://nextjs.org/docs/app/getting-started/server-and-client-components
