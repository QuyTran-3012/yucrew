### Biên JSON
```json library-rule
{"id":"typescript-json-border","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"rules/syntax/typescript.md","url":null,"accessed":null,"anchor":null,"source_digest":"f3aa92e3be7b8811f30a00f1893ab7af9440d3d3d3376270926e9e596b67362c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Ép `JSON.parse(raw) as User` rồi dùng ngay.
Đúng: Nhận `unknown`, kiểm từng trường trước khi tạo User.
Kiểm: test
Không áp dụng khi: Dữ liệu đã được kiểm ở cùng biên tin cậy.

### Giá trị patch
```json library-rule
{"id":"typescript-patch-values","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/01-javascript-typescript/06-typescript-type-system.md","url":null,"accessed":null,"anchor":null,"source_digest":"c8c327c8a0cad45fc48aeb6c3831993d66d95570f0a9313f3d54cf844c501158","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if (patch.notify) save(patch.notify)` bỏ qua `false`.
Đúng: Kiểm `!== undefined`; xét sự hiện diện key nếu hợp đồng phân biệt thiếu và undefined. Giữ riêng null, false, 0 và chuỗi rỗng.
Kiểm: test
Không áp dụng khi: Hợp đồng cố ý coi các giá trị đó là một.

### Union đầy đủ
```json library-rule
{"id":"typescript-exhaustive-union","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["O"],"sources":[{"repository":"owner-notes","path":"lessons/01-javascript-typescript/06-typescript-type-system.md","url":null,"accessed":null,"anchor":null,"source_digest":"c8c327c8a0cad45fc48aeb6c3831993d66d95570f0a9313f3d54cf844c501158","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["typescript-check-exhaustive-union"]}
```
Sai: `default: return "done"` gộp trạng thái mới.
Đúng: Xử lý từng `kind`; nhánh cuối gán phần còn lại vào `never`.
Kiểm: TypeScript: diagnostic 2322
Không áp dụng khi: Các biến thể còn lại thực sự cùng hành vi và được liệt kê rõ.

### Đọc sau khởi tạo
```json library-rule
{"id":"typescript-initialized-binding","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/01-javascript-typescript/01-execution-context.md","url":null,"accessed":null,"anchor":null,"source_digest":"f24ece509cfe47f2f2a6b7758eddadd3483c979aaf8ed7d34bb3b476bb2588bf","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["typescript-check-initialized-binding"]}
```
Sai: `const size = n ?? 25; var n = settings.size`.
Đúng: `const n = settings.size; const size = n ?? 25`.
Kiểm: ESLint: no-use-before-define
Không áp dụng khi: Khai báo hàm được gọi sớm có chủ đích và không phụ thuộc trạng thái chưa khởi tạo.

### Hoàn tất trong finally
```json library-rule
{"id":"typescript-finally-completion","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/01-javascript-typescript/01-execution-context.md","url":null,"accessed":null,"anchor":null,"source_digest":"f24ece509cfe47f2f2a6b7758eddadd3483c979aaf8ed7d34bb3b476bb2588bf","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["typescript-check-finally-completion"]}
```
Sai: `finally { return; }` che lỗi đang ném.
Đúng: `finally { release(); }` để lỗi truyền tiếp.
Kiểm: ESLint: no-unsafe-finally
Không áp dụng khi: Hợp đồng chủ ý thay kết quả hoặc lỗi đang chờ.

### Promise có chủ
```json library-rule
{"id":"typescript-promise-result","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/syntax/javascript.md","url":null,"accessed":null,"anchor":null,"source_digest":"9838c56c0dad1d46da3354c4b2f6e0ba7ae95eed0fb4913dd962978b8e60f12c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `save(); return ok` báo xong trước khi lưu.
Đúng: `await save(); return ok` hoặc trả promise cho caller.
Kiểm: ESLint: @typescript-eslint/no-floating-promises
Không áp dụng khi: Tác vụ nền có chủ sở hữu và xử lý rejection rõ ràng.

### Catch có xử lý
```json library-rule
{"id":"typescript-catch-error","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/syntax/javascript.md","url":null,"accessed":null,"anchor":null,"source_digest":"9838c56c0dad1d46da3354c4b2f6e0ba7ae95eed0fb4913dd962978b8e60f12c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `catch {}` bỏ qua lỗi lưu.
Đúng: Chỉ bắt lỗi dự kiến và xử lý; lỗi khác ném lại.
Kiểm: review
Không áp dụng khi: Lỗi dự kiến đã được xử lý đầy đủ theo hợp đồng.

### Assertion có căn cứ
```json library-rule
{"id":"typescript-assertion-invariant","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/syntax/typescript.md","url":null,"accessed":null,"anchor":null,"source_digest":"f3aa92e3be7b8811f30a00f1893ab7af9440d3d3d3376270926e9e596b67362c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `user!.email` khi tìm kiếm có thể không thấy.
Đúng: Kiểm `user === undefined` trước khi đọc email.
Kiểm: review
Không áp dụng khi: Bất biến đã được kiểm ngay trước phép truy cập.

### Trạng thái dùng chung
```json library-rule
{"id":"typescript-shared-mutation","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/01-javascript-typescript/06-typescript-type-system.md","url":null,"accessed":null,"anchor":null,"source_digest":"c8c327c8a0cad45fc48aeb6c3831993d66d95570f0a9313f3d54cf844c501158","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `items.sort()` đổi mảng caller còn dùng.
Đúng: `[...items].sort()` giữ nguyên mảng đầu vào.
Kiểm: test
Không áp dụng khi: Hợp đồng cho phép đổi mảng và caller đã giao quyền sở hữu.

### Thay thế async
```json library-rule
{"id":"typescript-substitution","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"rules/syntax/typescript.md","url":null,"accessed":null,"anchor":null,"source_digest":"f3aa92e3be7b8811f30a00f1893ab7af9440d3d3d3376270926e9e596b67362c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Adapter trả `undefined` khi hợp đồng hứa `Promise<User>`.
Đúng: Mỗi adapter giữ kiểu kết quả và hành vi lỗi đã hứa.
Kiểm: test
Không áp dụng khi: Adapter có hợp đồng khác và không dùng thay thế.

### Cổng nhỏ
```json library-rule
{"id":"typescript-narrow-port","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I","D"],"sources":[{"repository":"owner-notes","path":"rules/syntax/typescript.md","url":null,"accessed":null,"anchor":null,"source_digest":"f3aa92e3be7b8811f30a00f1893ab7af9440d3d3d3376270926e9e596b67362c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàm nhận cả client SDK nhưng chỉ gọi `get`.
Đúng: Nhận hàm `get(id): Promise<Item>`; caller nối SDK thật.
Kiểm: review
Không áp dụng khi: Các thao tác khác cùng cần cho một giao dịch hoặc gọi trực tiếp đủ rõ.

### Giới hạn tách
```json library-rule
{"id":"typescript-solid-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"rules/syntax/typescript.md","url":null,"accessed":null,"anchor":null,"source_digest":"f3aa92e3be7b8811f30a00f1893ab7af9440d3d3d3376270926e9e596b67362c","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tách mỗi phép biến đổi chuỗi thành lớp chuyển tiếp.
Đúng: Giữ parse và kiểm trường cùng hàm khi chúng cùng một hợp đồng.
Kiểm: review
Không áp dụng khi: Phần xử lý có lý do thay đổi độc lập hoặc cần cô lập I/O.
