Phạm vi: client component; không cấm fetch trong Server Component.

### State theo bản ghi
```json library-rule
{"id":"react-record-state","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/01-react-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"6a21f7c5220892dc70538f1a88ae7d4127f0144024a248f83ee4c5806a0834e0","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Giữ draft A khi mở B.
Đúng: Dùng key theo ID bản ghi để khởi tạo editor mới khi đổi bản ghi.
Kiểm: test
Không áp dụng khi: Cần giữ draft riêng cho từng bản ghi; lưu theo ID.

### Key ổn định
```json library-rule
{"id":"react-stable-keys","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/01-react-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"6a21f7c5220892dc70538f1a88ae7d4127f0144024a248f83ee4c5806a0834e0","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Dùng index làm key cho danh sách có thể đổi thứ tự.
Đúng: Dùng ID ổn định của từng bản ghi để state theo đúng hàng.
Kiểm: test
Không áp dụng khi: Danh sách cố định, không thêm, xóa hay đổi thứ tự.

### Effect và vòng đời
```json library-rule
{"id":"react-external-effect","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/02-hooks-lifecycle.md","url":null,"accessed":null,"anchor":null,"source_digest":"5b370b354114204fe94c0a028d8be2b196233d212e8a02a3d01329b8162ce38d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mở kết nối trong effect mà không đóng.
Đúng: Effect đồng bộ hệ thống ngoài; cleanup hủy đăng ký hoặc đóng kết nối đã mở.
Kiểm: test
Không áp dụng khi: Không có tài nguyên hay đăng ký cần dọn.

### Kết quả cũ
```json library-rule
{"id":"react-stale-response","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/02-hooks-lifecycle.md","url":null,"accessed":null,"anchor":null,"source_digest":"5b370b354114204fe94c0a028d8be2b196233d212e8a02a3d01329b8162ce38d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Phản hồi A đến sau B và ghi đè B.
Đúng: Khi ID đổi, hủy hoặc bỏ qua kết quả cũ trước khi cập nhật state.
Kiểm: test
Không áp dụng khi: Yêu cầu không bất đồng bộ hoặc kết quả cũ vẫn thuộc cùng ý định.

### Closure hiện hành
```json library-rule
{"id":"react-stale-closure","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/02-hooks-lifecycle.md","url":null,"accessed":null,"anchor":null,"source_digest":"5b370b354114204fe94c0a028d8be2b196233d212e8a02a3d01329b8162ce38d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["react-check-exhaustive-deps"]}
```
Sai: Interval giữ count ban đầu và luôn đặt count + 1.
Đúng: Dùng setCount(c => c + 1); effect đọc giá trị phản ứng cần đủ dependency.
Kiểm: ESLint react-hooks/exhaustive-deps và test
Không áp dụng khi: Callback cố ý chụp snapshot tại thời điểm đăng ký.

### State suy ra
```json library-rule
{"id":"react-derived-state","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/02-hooks-lifecycle.md","url":null,"accessed":null,"anchor":null,"source_digest":"5b370b354114204fe94c0a028d8be2b196233d212e8a02a3d01329b8162ce38d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Lưu danh sách lọc rồi đồng bộ bằng effect.
Đúng: Tính danh sách từ props và state khi render.
Kiểm: review
Không áp dụng khi: Bản sao là bản nháp độc lập cần chỉnh sửa.

### Hợp đồng wrapper
```json library-rule
{"id":"react-wrapper-contract","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/03-component-custom-hooks.md","url":null,"accessed":null,"anchor":null,"source_digest":"cdfabb3b93d10f87fae7ff882d23e61cb14f78c5d8d06678ee08bc0d219f8e93","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Wrapper bỏ disabled, onClick, ref hoặc tên truy cập.
Đúng: Chuyển đủ các prop đó tới nút và giữ ngữ nghĩa, bàn phím, accessibility.
Kiểm: test
Không áp dụng khi: Component không hứa thay thế nút và công bố hợp đồng khác.

### Nút trong form
```json library-rule
{"id":"react-form-button","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/03-component-custom-hooks.md","url":null,"accessed":null,"anchor":null,"source_digest":"cdfabb3b93d10f87fae7ff882d23e61cb14f78c5d8d06678ee08bc0d219f8e93","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Nút trợ giúp trong form thiếu type và gửi form.
Đúng: Dùng type="button" cho trợ giúp; type="submit" cho nút gửi.
Kiểm: test
Không áp dụng khi: Nút chủ ý gửi form.

### Biến thể component
```json library-rule
{"id":"react-component-extension","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O"],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/03-component-custom-hooks.md","url":null,"accessed":null,"anchor":null,"source_digest":"cdfabb3b93d10f87fae7ff882d23e61cb14f78c5d8d06678ee08bc0d219f8e93","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thêm nhánh loại thực tế ở nhiều component nút.
Đúng: Khi có nhiều biến thể thật, nhận nội dung qua children hoặc prop rõ nghĩa.
Kiểm: review
Không áp dụng khi: Chỉ có một biến thể và chưa cần mở rộng.

### Props vừa đủ
```json library-rule
{"id":"react-narrow-props","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/04-redux-context.md","url":null,"accessed":null,"anchor":null,"source_digest":"d8457587861535993abdc4f1a9178b844e3d6799328c053424c0852bc0bbefa1","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàng chỉ hiện tên nhưng nhận cả store và các lệnh ghi.
Đúng: Truyền tên và callback hàng thực sự dùng.
Kiểm: review
Không áp dụng khi: Component thực sự cần toàn bộ hợp đồng store.

### Ranh giới phụ thuộc
```json library-rule
{"id":"react-dependency-seam","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["D"],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/03-component-custom-hooks.md","url":null,"accessed":null,"anchor":null,"source_digest":"cdfabb3b93d10f87fae7ff882d23e61cb14f78c5d8d06678ee08bc0d219f8e93","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Component tự tạo client cố định dù cần thay nguồn dữ liệu.
Đúng: Nhận hàm tải qua prop khi cần thay nguồn hoặc kiểm thử.
Kiểm: review
Không áp dụng khi: Chỉ có một nguồn ổn định và gọi trực tiếp là đủ.

### Đo trước memo
```json library-rule
{"id":"react-measure-memo","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/02-react-nextjs/05-react-performance.md","url":null,"accessed":null,"anchor":null,"source_digest":"5cad3602a021ddad8a29ab30f1cffcfe613c67027481f2b3a608bbb26f17a79e","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bọc mọi component bằng memo theo thói quen.
Đúng: Đo thao tác chậm rồi chỉ memo phần có ích; đo lại.
Kiểm: review
Không áp dụng khi: Memo cần giữ danh tính theo hợp đồng dependency đã xác định.

