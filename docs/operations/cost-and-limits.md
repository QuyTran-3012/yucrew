# Chi phí và hạn mức

Mở **Chi phí** để xem mức dùng theo dự án, thời gian và nhóm, cùng số đã dùng, đang giữ hoặc chờ đối soát. Mở một dòng để xem các lượt gọi và đi tới lượt chạy liên quan. Ask Manager cũng xuất hiện trong chi phí; câu hỏi liên quan nhiều dự án được tính ở phạm vi tất cả dự án.

**Chưa rõ** nghĩa là thiếu dữ liệu để tính, không có nghĩa là bằng không. **Chưa có giá** nghĩa là chưa có giá phù hợp để tính chi phí. Quota chưa rõ không tự chặn công việc; xem [Tài khoản và model](accounts.md) để kiểm tra tài khoản.

## Đổi hạn mức và múi giờ

Chủ sở hữu có thể đổi hạn mức ngày cho dự án và toàn hệ thống trong **Chi phí** hoặc **Cài đặt**. Nhập lý do và xem số đã dùng cùng số đang giữ trước khi xác nhận. Nếu người khác vừa đổi, tải lại và kiểm tra giá trị mới trước khi lưu. Hạ hạn mức không dừng lượt đang chạy; lượt mới chờ khi không còn đủ quỹ. Yêu cầu đã bị chặn không tự chạy lại khi nâng hạn mức: mở yêu cầu và chọn chạy lại sau khi kiểm tra.

**Múi giờ** sửa được trong **Cài đặt** và quyết định ranh giới ngày của hạn mức. Khi đổi múi giờ, phần đã dùng vẫn thuộc ngày cũ. Có thể chọn **Về mặc định** cho các mục được phép; xem giá trị và xác nhận trước khi áp dụng.

Khi một lượt còn chờ đối soát, không coi số chưa biết là không có chi phí. Với Ask Manager, kiểm tra nhà cung cấp và xử lý khoản giữ theo [hướng dẫn Ask Manager](ask-manager.md#hỏi-lại-và-chi-phí).

## Chi tiết vận hành

### Hạn mức lấy từ đâu

Khi có chính sách trong database, dòng mới nhất của project được ưu tiên. Nếu
project chưa có dòng riêng, hệ thống dùng dòng toàn cục mới nhất. Nếu chưa có
dòng nào phù hợp, hệ thống dùng cấu hình môi trường `YUCREW_PROJECT_DAY_TOKENS`
và `YUCREW_GLOBAL_DAY_TOKENS`. Giá trị mặc định lần lượt là 2.000.000 và
4.000.000 token mỗi ngày. Màn hình ghi **From settings** khi giá trị đến từ cấu
hình. Chính sách trong database lưu mức token, phần trăm cảnh báo, người đổi,
lý do, revision và thời điểm.

Khi giảm trần dưới số đã dùng và đang giữ, lượt đang chạy tiếp tục, lượt mới bị chặn. Múi giờ được đổi tại **Cài đặt** và quyết định ranh giới ngày.

### Đọc các giá trị

- **Unknown / Chưa rõ** ở Cost nghĩa là thiếu dữ liệu usage cần thiết để tính
  token hoặc xác định nhóm. Bản ghi vẫn nằm trong tổng số lượt gọi; số token
  không được thay bằng 0.
- **No price yet / Chưa có giá** nghĩa là usage có thể tồn tại nhưng chưa có
  bảng giá phù hợp với provider, model và thời điểm gọi. Chi phí không được ghi
  là 0.
- **Quota unknown / Quota chưa rõ** nghĩa là CLI chưa báo thành công hoặc hết
  quota gần đây. YuCrew không đọc quota trực tiếp từ nhà cung cấp. Trạng thái
  quá sáu giờ hoặc chưa từng có dữ liệu hiện là chưa rõ; nó không chặn và cũng
  không thay đổi CLI đã ghim của stage.

### Bảng giá

Bản phát hành hiện tại chưa có lệnh admin để nạp bảng giá. Đã kiểm tra
`python -m aegisflow.admin.cli --help`; danh sách lệnh không có lệnh quản lý
tariff. Vì vậy không có lệnh nạp giá được hỗ trợ để chạy trên máy vận hành.
Không chèn giá trực tiếp vào database: khi có lệnh nạp chính thức, tài liệu này
cần ghi cú pháp và cách kiểm tra dữ liệu trước khi sử dụng.

### Kiểm tra khi vận hành

Chọn đúng dự án và khoảng thời gian, mở lượt gọi để xem lượt chạy liên quan. Khi thiếu usage, chờ đối soát; khi đổi trần, ghi lý do và theo dõi số đã dùng, đang giữ và chờ đối soát.
