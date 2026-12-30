# Tài khoản và model

Mở **Tài khoản & model** để xem tài khoản, trạng thái, quota, số việc đang chạy và các model được phép dùng. Chỉ chủ sở hữu có thể xem và thay đổi thông tin tài khoản. Nếu dịch vụ xử lý chưa chạy, trang sẽ báo và các thao tác cần dịch vụ phải chờ.

## Thêm và kiểm tra

Chọn **Thêm tài khoản**, rồi chọn Codex, Claude hoặc API key và làm theo hướng dẫn. Với API key, chọn nhà cung cấp hoặc địa chỉ riêng. Đăng nhập Codex bằng mã thiết bị hoặc trình duyệt trên máy chạy YuCrew; Claude dùng trình duyệt trên máy đó hoặc dán mã. Không đưa khóa hay mã đăng nhập vào địa chỉ trang hoặc dòng lệnh.

Kiểm tra tài khoản trước khi lưu. Việc kiểm tra model có thể dùng một lượng nhỏ token. Sau khi lưu, mở **Model** để xem danh sách, thời điểm kiểm tra và bật hoặc tắt model được phép dùng. **Lấy danh sách model** không tốn token; nếu không lấy được danh sách, có thể nhập tên model rồi kiểm tra. Claude đăng nhập cần nhập tên model. Làm mới hoặc kiểm tra lại khi model bị từ chối hay trạng thái đã cũ.

## Chọn tài khoản cho công việc

Mở [Phân công](agents.md#phân-công) để chọn thứ tự tài khoản và model cho từng vai trò, từng bước hoặc Ask Manager. Chỉ model đang bật mới chọn được. Khi tắt model hoặc tài khoản đang được phân công, đọc cảnh báo về công việc bị ảnh hưởng trước khi xác nhận. Thay đổi áp dụng từ bước bắt đầu sau đó; bước đang chạy giữ lựa chọn của mình.

Khi hết quota, hệ thống thử lựa chọn phù hợp tiếp theo; nếu hết quota giữa một bước thì chỉ chuyển sang tài khoản cùng loại. Nếu chưa có lựa chọn phù hợp, công việc chờ và trang nêu lý do. **Thử ngay** đánh thức lượt đang chờ nhưng không xóa lịch sử đã thử. Có thể điều chỉnh số việc chạy cùng lúc trong thẻ tài khoản; giảm số này không dừng việc đang chạy.

## Khi cần xử lý

- **Cần đăng nhập lại**: chờ tài khoản hết bận rồi chọn đăng nhập lại hoặc nhập khóa mới, sau đó kiểm tra.
- **Model bị từ chối**: kiểm tra tên và quyền dùng ở nhà cung cấp, rồi kiểm tra lại model.
- **Hết quota**: chờ thời điểm mở lại hoặc chọn **Thử ngay** khi phù hợp.
- **Dịch vụ xử lý không chạy**: mở [Docker và hệ thống](docker-install.md#docker-và-hệ-thống) để kiểm tra dịch vụ.

Tắt hoặc xóa tài khoản không xóa lịch sử và chi phí. Tài khoản đang được dùng phải chờ kết thúc trước khi xóa. Nếu muốn khóa không còn hiệu lực ở nhà cung cấp, hãy thu hồi tại nhà cung cấp. Bản sao lưu không chứa thông tin đăng nhập; sau khi khôi phục cần kết nối lại tài khoản.

## Chi tiết vận hành

### Điều kiện dịch vụ xử lý và cách chọn tài khoản

Dịch vụ xử lý phải chạy, công cụ phải được chứng nhận và bật, đường dẫn công cụ hợp lệ và không cho người khác sửa. Xem [chứng nhận công cụ](docker-install.md#công-cụ-và-chứng-nhận-cli). Tài khoản bị bỏ qua khi đang tắt, cần đăng nhập, đang đổi, bận, bị giới hạn, đã thử trong đợt hoặc không có model đang bật và dùng được. Thứ tự tài khoản và model được chọn ở **Phân công**. Bước mới chọn lựa chọn đầu tiên đủ điều kiện; sau lượt đầu, các lượt lại giữ loại CLI đã chọn. Lượt mới bắt đầu lại từ đầu, không nối phiên cũ.

### Khi hết quota

Khi hết quota giữa bước, hệ thống đối soát lượt cũ rồi thử tài khoản đủ điều kiện cùng loại CLI. Nếu không còn, bước chờ; thời gian chờ không tính vào thời gian chạy. Nếu nhà cung cấp báo giờ hồi, lần thử sau giờ đó 60 giây; nếu không, lần đầu sau 30 phút rồi mỗi giờ. Giới hạn tốc độ ngắn có lịch riêng. Có thể tạm dừng hoặc hủy khi chờ; **Thử ngay** không xóa danh sách đã thử.

### Thông tin đăng nhập và bản sao lưu

Thông tin đăng nhập nằm trong thư mục dữ liệu riêng của từng tài khoản, chỉ dịch vụ xử lý được đọc. Khóa API được bảo vệ khi lưu; bản sao lưu không chứa khóa, phiên đăng nhập hay khóa giải mã. Sau khôi phục, dịch vụ tạm dừng và cần đăng nhập hoặc nhập khóa mới, kiểm tra lại trước khi tiếp tục. Xóa tài khoản giữ lịch sử và chi phí, xóa thông tin đăng nhập tại máy; muốn khóa hết hiệu lực phải thu hồi tại nhà cung cấp.

### Các thông báo thường gặp

| Thông báo                               | Ý nghĩa và cách xử lý                                          |
| --------------------------------------- | -------------------------------------------------------------- |
| Đăng nhập không thành công hoặc hết hạn | Đăng nhập lại; Claude có 10 phút, Codex có 15 phút.            |
| Không có dịch vụ xử lý                  | Khởi động dịch vụ và kiểm tra cấu hình công cụ.                |
| Nhà cung cấp từ chối khóa               | Nhập lại hoặc tạo khóa mới rồi kiểm tra.                       |
| Địa chỉ không trả lời                   | Kiểm tra địa chỉ HTTPS và kết nối, nhập lại khóa rồi kiểm tra. |
| Model không dùng được                   | Kiểm tra quyền tại nhà cung cấp và kiểm tra lại model.         |
| Hết quota, chưa rõ giờ hồi              | Chờ lịch tự thử hoặc chọn **Thử ngay**.                        |
| Tài khoản đang được dùng                | Chờ lượt kết thúc trước khi xóa hoặc đăng nhập lại.            |

### Số bước chạy cùng lúc

Mặc định mỗi tài khoản chạy tối đa hai bước; có thể chọn từ một đến bốn. Giảm giới hạn không dừng lượt đang chạy. Các lượt dùng chung quota; lượt thăm dò sau khi hết quota chạy một mình. Xóa, thu hồi, đăng nhập lại và kiểm tra thông tin đăng nhập phải chờ mọi lượt kết thúc. Codex chỉ chia sẻ đăng nhập khi còn hạn hơn 75 phút và lần gia hạn gần nhất chưa tới bảy ngày; nếu không xác định được thì chạy lần lượt. Claude bắt đầu độc quyền, sau câu trả lời model đầu tiên các lượt khác mới được dùng chung.

### Ngừng token thuê bao Claude

Token thuê bao kiểu cũ không còn được nhận. Dùng API key hoặc đăng nhập Claude trên trang. Khi nâng cấp, tài khoản dùng token cũ bị thu hồi và cần tạo tài khoản đăng nhập mới; lịch sử được giữ. Dịch vụ xử lý sẽ xóa thông tin cũ trên máy khi quét thành công và tài khoản hết bận. Bản sao lưu cũ, ảnh đĩa hoặc bản sao thủ công vẫn có thể chứa token: xử lý theo chính sách lưu trữ và thu hồi token tại nhà cung cấp.
