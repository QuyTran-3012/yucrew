# Library

**Library** trả lời câu hỏi: dùng một công nghệ thế nào cho đúng? **Kiến thức & quy tắc** giữ quy ước và bài học của dự án. Quy tắc của kho dự án vẫn được ưu tiên; Library không tự cấp thêm quyền hay tự kích hoạt thay đổi.

Mở **Library** để xem các thẻ stack, phiên bản hỗ trợ, số quy tắc và dự án đang dùng. Dùng ô tìm kiếm để tìm trong toàn Library. Chọn một stack để xem tổng quan, quy tắc cùng ví dụ, file mẫu, kiểm tra và ca lỗi; phần mở rộng cho biết nguồn và thông tin kiểm chứng. Nếu một mục chưa có dữ liệu, trang sẽ cho biết.

**Đề xuất bổ sung** cho biết các gói ngoài Library đã được chọn trong kế hoạch, dự án sử dụng và thời điểm ghi nhận. Đây là thông tin để cân nhắc bổ sung, không tự sửa Library. Trang Library chỉ để xem; việc chuẩn bị, duyệt và kích hoạt nội dung vẫn qua quy trình quản lý phiên bản.

Mở **Kiến thức & quy tắc** khi muốn xem quy ước riêng và bài học của dự án. Ở trang một lượt chạy, xem nội dung Library và Knowledge đã được dùng để hiểu nguồn thông tin của từng bước.

## Bản cài Docker

Library đi kèm có hiệu lực ngay sau `./yucrew install`: bước migration nhập và duyệt bản đó dưới tên `installation`, API và worker chạy với `YUCREW_LIBRARY=bundled`. Cập nhật YuCrew có nội dung Library mới thì bản mới được nhập và dùng cho yêu cầu mới; yêu cầu đang chạy giữ bản đã ghim. Mục đã thu hồi vẫn không được cấp cho agent. Mỗi project vẫn cần chủ sở hữu mở **Stack của project** và xác nhận stack.

Chưa làm được trên bản Docker: tự bật một bản Library khác hoặc một skill thêm từ link, vì bước kích hoạt trong Agent Registry đòi biên nhận phát hành.

## Chi tiết vận hành

### Cấu trúc

- `format.json`: kiểu, trường, đường dẫn và quy tắc digest; xem thêm [định dạng](library-format.md).
- `foundation/rules.md`: rule chung; `stacks/<id>/`: từng stack và phụ thuộc theo ID.
- Mỗi stack có `stack.yaml` (JSON hợp lệ), `rules.md`, `review.md`, `checks.json`, mẫu test, `cases/` và mẫu chạy. `syntax.md`, `structure.md`, `templates/` là tùy chọn trong format; thiếu thì ghi rõ chưa có.
- Đường dẫn trong manifest tính từ thư mục stack; `source.path` chỉ là nhãn trong repository nguồn. Không dùng symlink hoặc đường dẫn thoát thư viện.

### Thêm một stack

1. Viết báo cáo tìm hiểu cú pháp, cấu trúc và mẫu file; kiểm nguồn, phiên bản, quyền sử dụng và chạy thử trước khi đưa các phần đó vào gói. Ghi nguồn, digest, phạm vi và quyền dùng; quyền chưa rõ thì giữ draft.
2. Tạo `stacks/<id>/stack.yaml` theo `format.json`: ID trùng thư mục, khai detector, dependency, phạm vi, map phiên bản AND và các đường dẫn. Không sao chép rule của stack phụ thuộc; thiếu dependency hoặc có vòng phải chặn.
3. Viết `rules.md` và `review.md`: mỗi rule có metadata, ví dụ sai/đúng, cách kiểm và ngoại lệ; xét cả trường hợp tách quá tay. Không override an toàn.
4. Khai `checks.json` và mẫu test. Check chỉ được chặn khi mẫu dương, âm, ngoại lệ cùng receipt chứng minh đúng nguyên nhân; ghim tool/config và chạy trong sandbox, không nạp config hay plugin của repo đích. Xem [chứng minh mẫu](library-format.md#chứng-minh-mẫu).
5. Thêm case minh họa với nguồn, quyền, phiên bản và Before/After; chạy cùng oracle để chứng minh lỗi và bản sửa. Chưa kiểm được thì giữ draft. Case thật thuộc riêng project, đợt này không đưa vào kho chung. Case không vào prompt trước khi pilot chứng minh lợi ích; mặc định `cases_rag=off`. Pilot chưa đạt; case vẫn bị khóa.
6. Sau khi kiểm báo cáo và nguồn, bổ sung `syntax.md`, `structure.md` và `templates/`; mỗi mẫu file có test, nguồn, quyền và trạng thái. Mẫu chưa chạy được giữ draft.
7. Chạy validator theo `format.json` để kiểm trường, ID, đường dẫn, dependency, nguồn, digest và receipt. Xét checklist và bằng chứng ở đúng revision/digest; sửa rồi kiểm lại nếu nội dung đổi.
8. Đóng gói release bất biến theo digest, đưa qua Agent Registry để người có quyền duyệt, kiểm và kích hoạt. Không coi khai báo trong file là kích hoạt.

### Trạng thái và thu hồi

`draft` là nội dung đang chuẩn bị, chưa đủ bằng chứng hoặc chưa rõ quyền. `verified` cần kiểm chứng tương ứng và receipt khớp; `approved` cần người có quyền xét bằng chứng đúng revision và digest. Chuyển theo thứ tự `draft → verified → approved`; approved chỉ là khai báo cho đến khi Registry đối chiếu và kích hoạt.

Khi nội dung lỗi thời, thu hồi với lý do `outdated` để ngừng cấp cho request mới; request đã ghim tiếp tục dùng bản đó đến khi xong. Khi có vấn đề quyền hoặc an toàn, hiện chỉ có lựa chọn thu hồi quyền và lỗi thời; thu hồi quyền: ngừng cấp, vô hiệu quyền dùng cache, dừng attempt và từ chối kết quả. Sổ thu hồi nằm ngoài snapshot; rollback không khôi phục quyền đã thu hồi.

Xem [hướng dẫn nâng cấp thư viện](library-upgrade.md) để nhập, duyệt, kích hoạt và thu hồi.
