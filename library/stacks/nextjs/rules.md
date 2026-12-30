### Biên server và client
```json library-rule
{"id":"nextjs-boundary","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"rules/syntax/react-nextjs.md","url":null,"accessed":null,"anchor":null,"source_digest":"d3072f4aeea391ebdcfb7e1ffddf8ef77c04663e281f2bed535b32b5bb9712b5","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Đưa truy vấn DB vào file `use client`.
Đúng: Page server đọc DB; lá client xử lý tương tác.
Kiểm: review
Không áp dụng khi: Phần đó chỉ là UI tương tác, không đọc server.

### Dữ liệu qua biên
```json library-rule
{"id":"nextjs-props","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"rules/syntax/react-nextjs.md","url":null,"accessed":null,"anchor":null,"source_digest":"d3072f4aeea391ebdcfb7e1ffddf8ef77c04663e281f2bed535b32b5bb9712b5","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Truyền cả bản ghi chứa secret tới Client Component.
Đúng: Chỉ truyền DTO tuần tự hóa đủ cho UI.
Kiểm: review
Không áp dụng khi: Không có dữ liệu đi qua biên client.

### Dữ liệu theo request
```json library-rule
{"id":"nextjs-request-read","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/06-nextjs-rendering.md","url":null,"accessed":null,"anchor":null,"source_digest":"09ae222f1d1ad4111bd07b9abe4345805bed01e804517b2b7b81257ebad6a9b8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tạo Promise đọc tồn kho ở cấp module.
Đúng: Sau `await connection()`, đọc nguồn trong page cho từng request.
Kiểm: test
Không áp dụng khi: Dữ liệu được phép cố định giữa các lượt đọc.

### Slug mới sau build
```json library-rule
{"id":"nextjs-new-slug","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/06-nextjs-rendering.md","url":null,"accessed":null,"anchor":null,"source_digest":"09ae222f1d1ad4111bd07b9abe4345805bed01e804517b2b7b81257ebad6a9b8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Next 15, `dynamicParams = false` rồi kỳ vọng slug mới hoạt động.
Đúng: Cho phép slug mới; kiểm nguồn và `notFound()` khi thiếu.
Kiểm: test
Không áp dụng khi: Tập slug được cố ý đóng tại build; Next 16 Cache Components dùng cách khác.

### API request bất đồng bộ
```json library-rule
{"id":"nextjs-async-request","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/07-nextjs-app-router.md","url":null,"accessed":null,"anchor":null,"source_digest":"15458a5706c9dffc1a98d255b49dcf91ce300b9cf11cab197d94af6b6d2c831d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["nextjs-check-async-params"]}
```
Sai: Next 16 đọc `params.slug` trực tiếp trong page.
Đúng: `const { slug } = await params`; await `searchParams` của page.
Kiểm: TypeScript
Không áp dụng khi: Handler đọc query từ URL, không từ prop page.

### Cookie và header
```json library-rule
{"id":"nextjs-request-context","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/07-nextjs-app-router.md","url":null,"accessed":null,"anchor":null,"source_digest":"15458a5706c9dffc1a98d255b49dcf91ce300b9cf11cab197d94af6b6d2c831d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Next 16 đọc `cookies()` trong scope `use cache` thường.
Đúng: Đọc `cookies()` và `headers()` ngoài scope cache; chỉ truyền giá trị cần thiết.
Kiểm: review
Không áp dụng khi: Không dùng API request trong phần cached.

### Chọn thời điểm dựng
```json library-rule
{"id":"nextjs-cache-mode","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/06-nextjs-rendering.md","url":null,"accessed":null,"anchor":null,"source_digest":"09ae222f1d1ad4111bd07b9abe4345805bed01e804517b2b7b81257ebad6a9b8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Coi page dựng lúc build là mới theo từng request.
Đúng: Chọn prerender cho nội dung chung; dựng theo request cho dữ liệu riêng hoặc cần mới.
Kiểm: test
Không áp dụng khi: Nội dung không đổi giữa các lượt và chấp nhận dùng lại.

### Làm mới cache
```json library-rule
{"id":"nextjs-refresh","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/07-nextjs-app-router.md","url":null,"accessed":null,"anchor":null,"source_digest":"15458a5706c9dffc1a98d255b49dcf91ce300b9cf11cab197d94af6b6d2c831d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `router.refresh()` được xem là xóa Data Cache.
Đúng: Next 16 chọn `updateTag` trong Action khi cần đọc ngay bản mới; `revalidateTag(tag, "max")` có thể trả bản cũ.
Kiểm: test
Không áp dụng khi: Dữ liệu không được cache phía server.

### Quyền tại điểm ghi
```json library-rule
{"id":"nextjs-authorization","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/07-nextjs-app-router.md","url":null,"accessed":null,"anchor":null,"source_digest":"15458a5706c9dffc1a98d255b49dcf91ce300b9cf11cab197d94af6b6d2c831d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Chỉ kiểm quyền lúc hiển thị form.
Đúng: Kiểm danh tính và quyền tài nguyên trong từng Server Action và Route Handler trước thao tác.
Kiểm: test
Không áp dụng khi: Handler công khai không truy cập tài nguyên cần quyền.

### Ranh giới chờ
```json library-rule
{"id":"nextjs-streaming","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/06-nextjs-rendering.md","url":null,"accessed":null,"anchor":null,"source_digest":"09ae222f1d1ad4111bd07b9abe4345805bed01e804517b2b7b81257ebad6a9b8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await` dữ liệu chậm trước khi trả `<Suspense>`.
Đúng: Đọc trong component con dưới Suspense để shell có thể gửi trước.
Kiểm: test
Không áp dụng khi: Shell thực sự cần dữ liệu đó trước khi hiển thị.

### Ranh giới lỗi
```json library-rule
{"id":"nextjs-errors","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/syntax/react-nextjs.md","url":null,"accessed":null,"anchor":null,"source_digest":"d3072f4aeea391ebdcfb7e1ffddf8ef77c04663e281f2bed535b32b5bb9712b5","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Chờ `loading.tsx` xử lý lỗi render.
Đúng: Dùng `error.tsx` cho lỗi vùng con và cung cấp cách phục hồi.
Kiểm: review
Không áp dụng khi: Lỗi đã được xử lý theo hợp đồng tại nguồn.

### SOLID trong App Router
```json library-rule
{"id":"nextjs-solid-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O","L","D"],"sources":[{"repository":"owner-notes","path":"rules/syntax/react-nextjs.md","url":null,"accessed":null,"anchor":null,"source_digest":"d3072f4aeea391ebdcfb7e1ffddf8ef77c04663e281f2bed535b32b5bb9712b5","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bọc `page.tsx`, `error.tsx` hay Server Action bằng interface để đủ chữ O, L, D.
Đúng: Tên file và chữ ký do Next.js quy định; đặt nghiệp vụ trong hàm thường nhận nguồn dữ liệu, page và Action gọi hàm đó.
Kiểm: review
Không áp dụng khi: Page chỉ đọc và hiện dữ liệu; gọi thẳng là đủ.
