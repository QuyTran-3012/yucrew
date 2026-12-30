# Ask Manager

**Ask Manager** là ô hỏi đáp có thể mở cạnh các trang. Chọn dự án rồi đặt câu hỏi; phần **Tất cả dự án** chỉ gồm những dự án bạn có quyền xem. Câu trả lời có nguồn để mở xem, sao chép hoặc tải báo cáo. Khi nguồn bị thu hồi hoặc bạn mất quyền xem, câu trả lời liên quan có thể bị ẩn; hãy hỏi lại sau khi kiểm tra quyền.

Trước khi hỏi, thêm tài khoản và bật model ở [Tài khoản và model](accounts.md), rồi xem lựa chọn cho Ask Manager ở [Phân công](agents.md#phân-công). Có thể dùng tài khoản đăng nhập Codex hoặc Claude hay API key. Tài khoản đăng nhập dùng chung quota với các bước khác; khi bận, câu hỏi có thể chờ. Các nút xem nhanh không cần gọi model vẫn dùng được khi chưa có tài khoản phù hợp.

Manager theo dõi công việc, xử lý theo luật trước và có thể hỏi model khi luật không giải quyết được lỗi. Ask Manager là nơi bạn chủ động đặt câu hỏi. Ask Manager chỉ đọc dữ liệu được phép: không tự duyệt, chạy lại, đổi cài đặt hay gộp thay bạn. Không gửi khóa hoặc thông tin bí mật trong câu hỏi.

## Hỏi lại và chi phí

Câu đầu trùng với câu đã hỏi trong ngày có thể dùng lại câu trả lời nếu dữ liệu chưa đổi; màn hình cho biết thời điểm trả lời. Chọn **Hỏi lại** để lấy câu trả lời mới và tính lượt dùng mới. Hạn mức mặc định là 200.000 token mỗi ngày, 20.000 token và tối đa sáu lượt gọi cho mỗi câu; công việc khác cũng dùng quỹ chung. Xem [Chi phí và hạn mức](cost-and-limits.md) khi hết quỹ hoặc cần đối soát.

Nếu không rõ nhà cung cấp đã nhận và tính lượt hỏi hay chưa, hệ thống không tự gửi lại. Kiểm tra mức sử dụng ở nhà cung cấp, rồi vào **Chi phí**, phần **Ask Manager**, để nhập số token thực tế hoặc nhận toàn bộ số đang giữ khi không tra được. Chỉ nhập số không khi nhà cung cấp xác nhận không có lượt gọi.

## Báo cáo và lịch sử

Có báo cáo ngày, tuần và theo yêu cầu. Lịch báo cáo mặc định tắt; khi bật, chọn giờ và ngôn ngữ. Lịch dùng cùng múi giờ với hạn mức và không chạy bù ngày đã bỏ lỡ. Cuộc trò chuyện hết hạn sau 30 ngày; chủ sở hữu cũng có thể xóa từng cuộc. Xóa cuộc trò chuyện không xóa thông tin chi phí cần đối soát.

Nếu trang báo thiếu tài khoản, cần đăng nhập, model không dùng được hoặc hết quota, hãy kiểm tra tài khoản và phân công. Với giới hạn của câu hỏi, hãy hỏi ngắn hơn; với giới hạn trong ngày, thử lại vào ngày sau hoặc xem hạn mức. Nếu nguồn không còn khả dụng, kiểm tra quyền rồi hỏi lại.

## Chi tiết vận hành

### Hạn mức và Cost

Mặc định Ask Manager có `200_000` token mỗi ngày, `20_000` token mỗi câu và tối đa
`6` lượt gọi mỗi câu. Trước mỗi lượt gọi, hệ thống giữ chỗ theo câu, quỹ ngày
chat, quỹ ngày toàn hệ thống và project khi có. Quỹ chung dùng chung với stage.

Các lượt Ask Manager đã gửi xuất hiện trong **Cost** với nguồn `ask_manager` và
CLI `ask-manager`; nếu gắn đúng một project thì có project đó, còn nhiều project
thì không gán riêng cho một project và chỉ hiện khi xem Cost ở phạm vi **Mọi
dự án**. Sổ Cost gộp usage đã tất toán và khoản đang
chờ đối soát, không đếm khoản giữ hai lần; token chưa biết không đổi thành `0`.

Chạm trần câu hoặc `6` lượt gọi thì câu dừng với `budget_question`. Hết quỹ chat
ngày thì dừng chat với `budget_day`; hết quỹ chung thì dừng với `budget_system`.
Các stage cũng chịu quỹ chung. Hãy hỏi ngắn hơn, thử ngày sau hoặc kiểm tra
Manager theo thông báo hiện ra.

### Báo cáo và lịch buổi sáng

Có báo cáo `day`, `week` và `request`. Báo cáo ngày gồm Cost, Quyết định, Lỗi và
Request đang chờ chủ dự án; báo cáo tuần gồm Cost, Lỗi, Fleet và Request đang chờ
chủ dự án. Lịch mặc định tắt. Khi bật, chọn giờ trong ngày và `en` hoặc `vi`;
timezone là timezone của budget policy, cùng ranh giới ngày với quỹ token.

Worker kiểm tra lịch theo ngày địa phương và tạo nhiều nhất một báo cáo cho mỗi
lịch trong mỗi ngày. Lịch không chạy bù ngày đã bỏ lỡ: chỉ ngày hiện tại
được xét; khi bật sau giờ đã chọn, ngày hiện tại được đánh dấu đã chạy và không
tạo báo cáo bù.

### Thư viện chữ

Thư viện dùng chung chỉ chứa các đoạn chữ đã lọc: tài liệu `docs/operations`,
bài học đã published/được phục vụ từ Knowledge, sự cố đã đóng trong cửa sổ
`180` ngày, quyết định Manager và thay đổi prompt/skill agent. Nó không chứa số
liệu, trạng thái đang chạy, log thô, mã nguồn, secret hay nội dung chat; không
ghi sang Knowledge của K14.

Worker cập nhật thư viện mỗi `3600` giây. Tài liệu được chia đoạn, che secret và
giữ `source_id`, version/digest, phạm vi và ngày nguồn. Sau khi sửa trang vận
hành, để worker chạy một lượt bảo trì; trang mới sẽ được đồng bộ, đoạn cũ bị
gỡ khỏi thư viện. Câu trả lời đã dùng đoạn bị gỡ sẽ bị ẩn; hãy hỏi lại.

### Lưu trữ và xóa

Cuộc chat hết hạn sau `30` ngày và worker dọn các cuộc đã hết hạn. Owner có thể
xóa từng cuộc; thao tác này cũng hủy câu đang xếp hàng hoặc đang chạy. Xóa chat
không xóa bản ghi chi phí tối thiểu cần cho đối soát. Sổ vẫn giữ mã lượt gọi,
model, trạng thái giữ chỗ, token đã dùng hoặc chưa biết và nguồn; sổ chi phí
không giữ văn bản câu hỏi hay câu trả lời.

### Mã lý do

| Lý do              | Nghĩa là gì                                  | Làm gì                                         |
| ------------------ | -------------------------------------------- | ---------------------------------------------- |
| `no_account`       | Chưa có tài khoản phù hợp                    | Thêm tài khoản trong **Tài khoản & model**     |
| `needs_signin`     | Tài khoản cần xử lý                          | Kiểm tra tài khoản trong **Tài khoản & model** |
| `model_missing`    | Model không khả dụng                         | Kiểm tra tài khoản và model                    |
| `quota`            | Tài khoản hết quota                          | Thử lại sau                                    |
| `rate_limited`     | Provider giới hạn lượt gọi                   | Thử lại sau                                    |
| `key`              | API key bị provider từ chối                  | Kiểm tra tài khoản                             |
| `money`            | Tài khoản nhà cung cấp thiếu tiền            | Nạp thêm tiền ở nhà cung cấp                   |
| `budget_question`  | Câu đã chạm trần token/lượt gọi              | Hỏi ngắn hơn hoặc giảm số lượt                 |
| `budget_day`       | Hết quỹ chat trong ngày                      | Thử ngày mai                                   |
| `budget_system`    | Hết quỹ chung trong ngày                     | Kiểm tra Manager hoặc thử ngày mai             |
| `provider_unclear` | Chưa biết provider đã nhận/tính tiền thế nào | Không tự gửi lại; chờ đối soát                 |
| `provider_refused` | Provider từ chối yêu cầu                     | Kiểm tra Manager và thử lại                    |
| `bad_answer`       | Không kiểm tra được câu trả lời              | Thử lại                                        |
| `too_large`        | Câu hỏi quá lớn                              | Hỏi ngắn hơn                                   |
| `source_withdrawn` | Nguồn không còn khả dụng                     | Kiểm tra quyền và hỏi lại                      |
| `expired`          | Câu hỏi hết hạn                              | Hỏi lại                                        |
| `worker_lost`      | Worker dừng bất ngờ                          | Hỏi lại                                        |
| `internal_error`   | Lỗi nội bộ                                   | Kiểm tra Manager và thử lại                    |

### Khi cần chủ sở hữu

Nếu worker không biết nhà cung cấp đã nhận lượt gọi hay chưa, câu hỏi kết thúc
với `provider_unclear` và lượt đó không bao giờ được tự gửi lại. Số token đã giữ
vẫn tính vào quỹ của ngày hôm đó cho tới khi chủ sở hữu chốt. Để quá lâu, Manager
mở sự cố "chờ tất toán".

Cách chốt: mở trang usage của nhà cung cấp, tìm lượt gọi theo giờ, rồi vào
**Cost**, khối **Ask Manager** ở đầu trang:

- biết số token thật thì bấm **Nhập số token thực tế** và nhập số đó;
- nhà cung cấp không ghi nhận lượt nào thì nhập `0`;
- không tra được thì bấm **Nhận toàn bộ số đang giữ**, hệ thống tính bằng đúng số đó.

Lần chốt được ghi vào nhật ký thay đổi với tên người làm.

Xử lý lỗi trong luồng chạy: xem [Manager tự xử lý lỗi](manager.md).
