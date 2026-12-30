### Đọc qua proxy
```json library-rule
{"id":"vue-reactive-read","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/01-vue-reactivity.md","url":null,"accessed":null,"anchor":null,"source_digest":"96ea3c51297ec7cc29c4738e316ff8c734bcdb326044acbe8ece0a2cd6e7e14a","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `const { fee } = state; computed(() => fee)` giữ số cũ.
Đúng: `computed(() => state.fee)` đọc nguồn hiện tại.
Kiểm: test
Không áp dụng khi: Cần snapshot tại thời điểm thao tác.

### Prop đổi khi còn mounted
```json library-rule
{"id":"vue-prop-source","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `useKey(props.id)` giữ giá trị lúc setup.
Đúng: `useKey(() => props.id)` khi composable đọc getter trong computed.
Kiểm: test
Không áp dụng khi: Cần snapshot ID cho một tác vụ.

### Computed thuần
```json library-rule
{"id":"vue-computed-pure","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/01-vue-reactivity.md","url":null,"accessed":null,"anchor":null,"source_digest":"96ea3c51297ec7cc29c4738e316ff8c734bcdb326044acbe8ece0a2cd6e7e14a","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `computed(() => { save(); return state.x })` vừa đọc vừa ghi.
Đúng: Computed chỉ tính; thực hiện lưu trong handler riêng.
Kiểm: review
Không áp dụng khi: Getter thuần.

### Dọn watch
```json library-rule
{"id":"vue-watch-cleanup","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Watch mở request mới mà để request cũ ghi kết quả.
Đúng: Dùng `onCleanup` hủy request cũ hoặc bỏ qua kết quả lỗi thời.
Kiểm: test
Không áp dụng khi: Callback không tạo tác vụ kéo dài.

### Chủ của watcher
```json library-rule
{"id":"vue-watch-owner","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tạo `watch` sau `await` rồi giả định scope tự dừng nó.
Đúng: Tạo đồng bộ trong scope, hoặc vào lại scope còn active và dừng khi đóng.
Kiểm: test
Không áp dụng khi: Watcher được quản lý và dừng tường minh bởi chủ khác.

### Đợi DOM
```json library-rule
{"id":"vue-dom-tick","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/01-vue-reactivity.md","url":null,"accessed":null,"anchor":null,"source_digest":"96ea3c51297ec7cc29c4738e316ff8c734bcdb326044acbe8ece0a2cd6e7e14a","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thêm hàng rồi đọc node cuối ngay trong watcher mặc định.
Đúng: Dùng watcher `flush: post` hoặc `await nextTick()` sau khi đổi state rồi đọc DOM.
Kiểm: test
Không áp dụng khi: Chỉ đọc state.

### Không đổi prop
```json library-rule
{"id":"vue-props-readonly","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["vue-check-props-readonly"]}
```
Sai: Con sửa `props.options.enabled` khi người dùng bấm Hủy.
Đúng: Sửa bản nháp riêng; emit giá trị khi xác nhận.
Kiểm: vue-tsc và test
Không áp dụng khi: Chỉ đọc prop, hoặc cha cung cấp callback có hợp đồng ghi rõ.

### Hợp đồng emit
```json library-rule
{"id":"vue-emit-contract","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["vue-check-emit-contract"]}
```
Sai: Con emit `confirm` nhưng cha nghe `save`.
Đúng: Khai báo emit và thống nhất tên, payload với cha.
Kiểm: vue-tsc và test
Không áp dụng khi: Component không phát sự kiện cho cha.

### Vòng đời composable
```json library-rule
{"id":"vue-composable-dispose","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Composable thêm listener mà không gỡ khi scope bị hủy.
Đúng: Đăng ký gỡ listener bằng `onScopeDispose` trong scope sở hữu.
Kiểm: test
Không áp dụng khi: Composable không sở hữu tài nguyên cần thu hồi.

### Mở rộng bằng slot
```json library-rule
{"id":"vue-slot-extension","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O"],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Component thêm nhánh riêng cho từng nội dung đầu hàng.
Đúng: Khi có biến thể thật, cung cấp slot để cha đổi nội dung.
Kiểm: review
Không áp dụng khi: Nội dung cố định.

### Thay component
```json library-rule
{"id":"vue-component-substitution","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Component thay thế bỏ qua sự kiện xác nhận mà cha cần.
Đúng: Biến thể giữ props, emit và hành vi đã hứa với cha.
Kiểm: test
Không áp dụng khi: Không dùng thay thế.

### Prop vừa đủ
```json library-rule
{"id":"vue-narrow-props","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Component chỉ hiện tên nhưng buộc nhận cả store có thao tác ghi.
Đúng: Nhận prop tên; cha giữ store.
Kiểm: review
Không áp dụng khi: Component thực sự cần các thao tác của store.

### Inject hợp đồng
```json library-rule
{"id":"vue-inject-port","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["D"],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Composable tự gắn client cụ thể khi cần hai nguồn dữ liệu.
Đúng: Nhận hoặc inject hàm tải theo hợp đồng; cha chọn adapter.
Kiểm: review
Không áp dụng khi: Chỉ một nguồn và gọi trực tiếp đủ rõ.

### Giới hạn tách
```json library-rule
{"id":"vue-split-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/03-vue-angular/02-vue-composition-api.md","url":null,"accessed":null,"anchor":null,"source_digest":"c86b7513ff05567a7477d2a5c3a44ca60ba408d1d26f384ea09eec59d88cdc22","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tách mỗi phép format template thành một composable chuyển tiếp.
Đúng: Giữ phép nhỏ tại component; tách khi có trách nhiệm đổi độc lập.
Kiểm: review
Không áp dụng khi: Logic cần chia sẻ hoặc cô lập tài nguyên.
