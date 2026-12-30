# Nâng cấp thư viện stack

Dành cho chủ sở hữu nâng từ schema 0019 lên 0021. Làm theo thứ tự; dừng khi một bước lỗi. Dùng đúng database của bản cài. Không đưa dữ liệu tài khoản vào hướng dẫn hay bằng chứng.

1. **Sao lưu và chuẩn bị.** Dừng worker, chờ lượt đang chạy dừng. Tạo và xác minh backup, rồi dừng các dịch vụ theo [hướng dẫn cập nhật và backup](first-run.md#8-cập-nhật-dừng-và-gỡ-cài-đặt) và [khôi phục](first-run.md#7-backup-restore-và-retention). Giữ bundle đã xác minh và bản mã cũ. Nếu backup hoặc xác minh thất bại, sửa lỗi và chạy lại; chưa nâng cấp. Cài mã và dependencies mới theo hướng dẫn cập nhật; chưa khởi động các dịch vụ.

2. **Kiểm tra schema.** Từ gốc bản mã mới, với `YUCREW_DATABASE_URL` đã cấu hình cho bản cài, chạy:

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend python -c 'import os; from aegisflow.db.engine import make_engine; from aegisflow.db.migrate import schema_report; e=make_engine(os.environ["YUCREW_DATABASE_URL"]); c=e.connect(); print(schema_report(c).revision); c.close(); e.dispose()'
   ```

   Xác nhận là `0019_ask_manager` trước khi tiếp tục. Nếu khác, dừng và xác định bản cài cùng lịch sử migration; không đoán hay sửa số revision.

3. **Migration.** Trong cùng môi trường, chạy:

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend python -c 'import os; from aegisflow.db.engine import make_engine; from aegisflow.db.migrate import migrate; e=make_engine(os.environ["YUCREW_DATABASE_URL"]); c=e.connect(); print(migrate(c).revision); c.commit(); c.close(); e.dispose()'
   ```

   Migration đi qua `0020_stack_library` đến `0021_library_scan`. Chạy lại lệnh kiểm tra schema ở bước 2 và xác nhận `0021_library_scan`. Nếu lỗi hoặc kết quả khác, giữ dịch vụ dừng; kiểm tra lỗi và bản sao lưu trước khi khôi phục theo hướng dẫn. Sau khi thành công, khởi động lại dịch vụ theo hướng dẫn cập nhật và kiểm tra console.

4. **Nhập và duyệt.** Mở **Thư viện**, xem thư viện đã cài. Chọn **Nhập thư viện**, rồi **Xác nhận nhập**. Kiểm tra bản phát hành xuất hiện. Mở bản đó, xem nội dung, nguồn và bằng chứng; chọn **Duyệt bản phát hành**, rồi **Xác nhận duyệt**. Kiểm tra trạng thái đã duyệt. Nhập và duyệt chưa đưa bản vào sử dụng. Nếu nội dung đổi, tải lại; nếu thiếu bằng chứng hoặc nguồn bị thu hồi, sửa nguồn và kiểm chứng lại trước khi nhập/duyệt. Xem [định dạng và chứng minh mẫu](library-format.md).

5. **Đưa vào hiệu lực.** Trong Agent Registry, mở phần **Thư viện**, chọn bản phát hành đã duyệt và xem giới hạn. Chọn **Lưu bản nháp**, rồi **Kiểm tra**. Xem kết quả và sửa lỗi trước khi kiểm tra lại. Chọn **Duyệt bản nháp**, rồi **Duyệt phiên bản** với số phiên bản hiển thị; xem xét revision, digest và bằng chứng. Nếu màn hình báo cần bằng chứng phát hành, hoàn tất phần đó cho đúng bản mã đang chạy trước ([bằng chứng phát hành](evaluation.md#đọc-trước-khi-kích-hoạt)). Nếu chưa có evaluation, chỉ xác nhận duyệt khi chưa đánh giá sau khi cân nhắc; evaluation thất bại không được bỏ qua. Kiểm tra bản đang dùng sau khi duyệt. Chi tiết ở [Agent Registry](agents.md).

6. **Xác nhận stack của project.** Mở stack của project, xem các thư mục và stack được đề xuất. Sửa lựa chọn nếu cần, rồi chọn **Xác nhận lựa chọn**. Kiểm tra lại danh sách đã xác nhận. Dòng nào báo ngoài phạm vi hỗ trợ thì màn hình ghi rõ phiên bản được hỗ trợ: chọn **Xóa** ở dòng đó, app đó sẽ không nhận hướng dẫn của stack này; không coi dữ liệu chưa rõ là tương thích.

7. **Thu hồi và quay lại khi cần.** Trong chi tiết bản phát hành, chọn nguồn và **Thu hồi nguồn**, chọn **Lỗi thời** hoặc **Thu hồi quyền**, rồi **Xác nhận thu hồi**. Kiểm tra trạng thái nguồn và số mục, lượt chạy bị ảnh hưởng. Lỗi thời ngừng cấp cho request mới; request đã ghim tiếp tục dùng nội dung đã ghim. Thu hồi quyền còn ngừng lượt bị ảnh hưởng và từ chối kết quả. Giao diện hiện không có lý do riêng cho sự cố an toàn; xử lý sự cố và không cấp lại nguồn chưa an toàn. Nếu thao tác thất bại, tải lại và xem trạng thái trước khi thử lại. Trong Registry, mở **Lịch sử**, chọn bản từng active còn hợp lệ và **Quay lại**; kiểm tra bản đang dùng. Không thể dùng rollback để khôi phục quyền đã thu hồi; chọn bản còn quyền. Muốn khôi phục database trước nâng cấp, dùng bundle đã xác minh và mã tương ứng theo [quy trình restore](first-run.md#7-backup-restore-và-retention), không chỉ quay lại Registry.

Request cũ không có Library tiếp tục không có Library; request đã ghim giữ snapshot của nó qua retry và restart. Nếu snapshot thiếu, hỏng hoặc không tương thích, request bị chặn; khôi phục đúng snapshot hoặc xử lý theo [Agent Registry](agents.md#request-bị-chặn). Không tự gắn bản mới vào request cũ.

**Chưa bật:** case production vẫn bị khóa cho đến khi thử nghiệm đạt; check Library hiện chỉ đưa khuyến nghị, không là cổng chặn. Thiếu thư mục tool được cấu hình cho worker thì check cần tool báo `tool_missing`, không phải kết quả đạt. Các check chỉ hỗ trợ mẫu báo `sample_only`. Bộ chứng minh mẫu cần thêm tool/browser cho một số stack; thiếu thì giữ mục chưa chứng minh ở draft, không tự tải. Xem [điều kiện tool](library-format.md#chứng-minh-mẫu) và [check trên mã project](library-format.md#check-trên-mã-project).
