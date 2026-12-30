### Khởi động sau cấu hình
```json library-rule
{"id":"nodejs-startup","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":"4.1#2","source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `nextTick` báo ready khi `readFile` còn chạy.
Đúng: Hàm bootstrap đợi đọc, kiểm cấu hình rồi mới mở client; phần đọc tách khỏi phục vụ.
Kiểm: test.
Không áp dụng khi: Cấu hình tùy chọn có fallback đã kiểm.

### Đợi công việc cuối
```json library-rule
{"id":"nodejs-completion","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":"4.1#4","source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `unref()` timer bắt buộc rồi CLI thoát sớm.
Đúng: Giữ reference và đợi hoàn tất trước khi kết thúc.
Kiểm: test.
Không áp dụng khi: Timer chỉ phục vụ bảo trì tùy chọn.

### Giữ event loop thông thoáng
```json library-rule
{"id":"nodejs-cpu","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tính CPU dài đồng bộ trong callback phục vụ.
Đúng: Chuyển việc dài sang worker thread có giới hạn hàng đợi.
Kiểm: review.
Không áp dụng khi: Tính toán nhỏ, thời gian đã đo phù hợp.

### Giải mã qua ranh giới
```json library-rule
{"id":"nodejs-utf8","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/02-stream-worker.md","url":null,"accessed":null,"anchor":"4.2#1","source_digest":"1baa340dbacc27df706cc3e99eb8edf8f2ecd7d5c6698c36882c2696b97a0dee","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `chunk.toString("utf8")` riêng từng mảnh.
Đúng: Dùng một `StringDecoder` cho cả stream và gọi `end()`.
Kiểm: test.
Không áp dụng khi: Dữ liệu nhị phân không được giải mã.

### Điều tiết stream
```json library-rule
{"id":"nodejs-backpressure","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/02-stream-worker.md","url":null,"accessed":null,"anchor":"4.2#2","source_digest":"1baa340dbacc27df706cc3e99eb8edf8f2ecd7d5c6698c36882c2696b97a0dee","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tiếp tục `write()` sau khi trả `false`.
Đúng: Dùng `pipeline()`; nếu tự ghi, chờ `drain` và xử lý lỗi hoặc đóng.
Kiểm: test.
Không áp dụng khi: Không có writable stream.

### Hủy và giới hạn I/O
```json library-rule
{"id":"nodejs-abort","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/07-concurrency-reliability.md","url":null,"accessed":null,"anchor":null,"source_digest":"aba1af8eebd63d17d4b1f48bce723792aa452c4ed8240de76a99940068514874","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `fetch` không deadline, đọc body vô hạn.
Đúng: Truyền `AbortSignal`, đặt deadline và giới hạn byte; hủy khi hết hạn.
Kiểm: test.
Không áp dụng khi: Không có I/O hay đầu vào cần giới hạn.

### Dừng có kiểm soát
```json library-rule
{"id":"nodejs-shutdown","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["nodejs-check-lifecycle"]}
```
Sai: SIGTERM gọi `process.exit()` khi còn ghi.
Đúng: Ngừng nhận việc, đợi việc đang chạy, đóng tài nguyên; giới hạn thời gian dừng.
Kiểm: test.
Không áp dụng khi: Tiến trình không sở hữu việc hay tài nguyên đang chạy.

### Đọc môi trường một lần
```json library-rule
{"id":"nodejs-config","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mỗi request đọc lại `process.env.PORT`.
Đúng: Bootstrap đọc và kiểm một lần, truyền cấu hình đã kiểm.
Kiểm: review.
Không áp dụng khi: Không dùng cấu hình môi trường.

### Mở rộng đích ghi
```json library-rule
{"id":"nodejs-extension","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/02-stream-worker.md","url":null,"accessed":null,"anchor":null,"source_digest":"1baa340dbacc27df706cc3e99eb8edf8f2ecd7d5c6698c36882c2696b97a0dee","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thêm đích stream phải sửa mọi producer.
Đúng: Khi có nhiều đích thật, producer nhận writable theo hợp đồng stream.
Kiểm: review.
Không áp dụng khi: Chỉ có một đích ổn định.

### Giữ hợp đồng writable
```json library-rule
{"id":"nodejs-substitution","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/02-stream-worker.md","url":null,"accessed":null,"anchor":null,"source_digest":"1baa340dbacc27df706cc3e99eb8edf8f2ecd7d5c6698c36882c2696b97a0dee","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Writable thay thế bỏ qua callback lỗi hoặc thứ tự chunk.
Đúng: Mọi đích thay thế giữ thứ tự, báo lỗi và hoàn tất theo hợp đồng.
Kiểm: test.
Không áp dụng khi: Không có đích thay thế cùng hợp đồng.

### Thu hẹp thao tác I/O
```json library-rule
{"id":"nodejs-narrow","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/02-stream-worker.md","url":null,"accessed":null,"anchor":null,"source_digest":"1baa340dbacc27df706cc3e99eb8edf8f2ecd7d5c6698c36882c2696b97a0dee","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bộ đọc nhận adapter bắt buộc cả `read` và `write`.
Đúng: Bộ đọc chỉ nhận thao tác đọc nó dùng.
Kiểm: review.
Không áp dụng khi: Caller thực sự cần cả đọc và ghi.

### Chọn ranh giới I/O
```json library-rule
{"id":"nodejs-io-seam","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["D"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/01-nodejs-internals.md","url":null,"accessed":null,"anchor":null,"source_digest":"0d1f9464ed0aaa91f7c063b3fe365cf56a658687920e2955c2dc407a8f6051b9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Logic retry tự tạo client mạng ở mỗi lần thử.
Đúng: Khi cần thay I/O, truyền thao tác gửi vào logic; gọi `fs` trực tiếp nếu đơn giản và không cần seam.
Kiểm: review.
Không áp dụng khi: Không có I/O hay biến thể cần cô lập.
