### Một trách nhiệm
```json library-rule
{"id":"foundation-responsibility","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"rules/architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"da9504f33a9cb629798c6bca166ddacccd314b04cd82421260439a58fd1584d8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tính giá kiêm gửi email.
Đúng: Tách tính và gửi khi đổi độc lập.
Kiểm: Tìm hai lý do sửa.
Không áp dụng khi: Hai việc luôn thuộc cùng quy tắc.

### Mở rộng có nhu cầu
```json library-rule
{"id":"foundation-extension","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O"],"sources":[{"repository":"owner-notes","path":"lessons/06-architecture-design-system/02-solid-design-patterns.md","url":null,"accessed":null,"anchor":null,"source_digest":"b20325c92286ce5a80324847eefeea1650ab8961c00e9a590946de0468d4eab2","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mỗi loại mới thêm nhánh ở nhiều nơi.
Đúng: Có biến thể thật: chọn qua hợp đồng chung.
Kiểm: Thêm một loại và đếm nơi phải sửa.
Không áp dụng khi: Chỉ có một hành vi; gọi trực tiếp.

### Thay thế đúng hành vi
```json library-rule
{"id":"foundation-substitution","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/06-architecture-design-system/02-solid-design-patterns.md","url":null,"accessed":null,"anchor":null,"source_digest":"b20325c92286ce5a80324847eefeea1650ab8961c00e9a590946de0468d4eab2","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàng FIFO mới trả phần tử cuối trước.
Đúng: Mọi bản giữ thứ tự, lỗi và kết quả đã hứa.
Kiểm: Chạy test hợp đồng với hai phần tử.
Không áp dụng khi: Hợp đồng khác nhau.

### Đầu vào vừa đủ
```json library-rule
{"id":"foundation-narrow-input","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"lessons/06-architecture-design-system/02-solid-design-patterns.md","url":null,"accessed":null,"anchor":null,"source_digest":"b20325c92286ce5a80324847eefeea1650ab8961c00e9a590946de0468d4eab2","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàm chỉ đọc nhận cả bộ thao tác ghi.
Đúng: Chỉ nhận thao tác đọc.
Kiểm: Tìm thao tác caller không dùng.
Không áp dụng khi: Các thao tác luôn cần cùng nhau.

### Phụ thuộc hợp đồng
```json library-rule
{"id":"foundation-dependency-contract","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["D"],"sources":[{"repository":"owner-notes","path":"lessons/06-architecture-design-system/02-solid-design-patterns.md","url":null,"accessed":null,"anchor":null,"source_digest":"b20325c92286ce5a80324847eefeea1650ab8961c00e9a590946de0468d4eab2","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàm tự chọn đồng hồ hệ thống để tính hạn.
Đúng: Nhận nguồn giờ qua hợp đồng.
Kiểm: Đổi nguồn giờ rồi kiểm kết quả.
Không áp dụng khi: Truyền giá trị là đủ.

### Không tách sớm
```json library-rule
{"id":"foundation-keep-simple","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["KISS","YAGNI"],"sources":[{"repository":"owner-notes","path":"rules/architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"da9504f33a9cb629798c6bca166ddacccd314b04cd82421260439a58fd1584d8","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Dựng registry cho một lời gọi và một biến thể.
Đúng: Gọi trực tiếp; tách khi có nhu cầu thật.
Kiểm: Tìm lớp chỉ chuyển tiếp.
Không áp dụng khi: Cần cô lập I/O khó kiểm thử.

### Giữ nguyên nhân lỗi
```json library-rule
{"id":"foundation-errors","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/coding.md","url":null,"accessed":null,"anchor":null,"source_digest":"433a35f0117705aae687cc7034ea6ad10913f0aba589098f4f8583e7d9ac7905","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bắt lỗi lưu rồi báo thành công.
Đúng: Trả lỗi hoặc ném lại, giữ nguyên nhân.
Kiểm: Cho lưu thất bại và kiểm caller nhận lỗi.
Không áp dụng khi: Hợp đồng cho phép bỏ qua lỗi đó.

### Giới hạn và dọn tài nguyên
```json library-rule
{"id":"foundation-resources","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/coding.md","url":null,"accessed":null,"anchor":null,"source_digest":"433a35f0117705aae687cc7034ea6ad10913f0aba589098f4f8583e7d9ac7905","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mở luồng không giới hạn và không đóng khi lỗi.
Đúng: Đặt giới hạn, đóng cả khi thành công hay lỗi.
Kiểm: Gây lỗi giữa chừng rồi kiểm đã đóng.
Không áp dụng khi: Hàm không sở hữu tài nguyên.

### Kiểm tra tại biên
```json library-rule
{"id":"foundation-validate-input","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/security.md","url":null,"accessed":null,"anchor":null,"source_digest":"74d61fafed8cdd3db7c7dad578cb06c76b8e52f94abefd48b11202d629feeb66","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Dùng kích thước từ người gọi mà không kiểm.
Đúng: Từ chối giá trị sai kiểu hoặc vượt giới hạn tại biên.
Kiểm: Thử giá trị sai và ngay ngoài giới hạn.
Không áp dụng khi: Đã kiểm tại cùng biên tin cậy.

### Bảo vệ log
```json library-rule
{"id":"foundation-private-logs","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/security.md","url":null,"accessed":null,"anchor":null,"source_digest":"74d61fafed8cdd3db7c7dad578cb06c76b8e52f94abefd48b11202d629feeb66","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Ghi secret hoặc dữ liệu cá nhân vào log.
Đúng: Chỉ ghi mã lỗi và metadata cần thiết.
Kiểm: Xét mọi trường đưa vào log.
Không áp dụng khi: Log không chứa đầu vào hay danh tính.

### Test có thể thất bại
```json library-rule
{"id":"foundation-meaningful-tests","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"rules/testing.md","url":null,"accessed":null,"anchor":null,"source_digest":"cbe33db3a199a370261c66b737506665ad7687ef91f4c6a391bd24b6c3d19c45","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Test gọi hàm nhưng không kiểm kết quả.
Đúng: So kết quả và lỗi với hợp đồng cụ thể.
Kiểm: Đổi hành vi cần bảo vệ; test phải đỏ.
Không áp dụng khi: Không có hành vi thực thi để kiểm.
