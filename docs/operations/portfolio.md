# Quản lý nhiều project

Trang **Manager** dành cho người vận hành YuCrew. Trang này đọc các project
mà bạn có quyền xem.

Xem [CLI và tài khoản](accounts.md) để quản lý credential, model và các stage
đang chờ quota.

## 1. Màn Manager

**Chờ bạn** gồm các cổng duyệt còn mở, request bị chặn và request thất bại.
Mỗi dòng có project, request, lý do và thời điểm; bảng hiện tối đa 50 dòng. **Dự án** cho biết request
đang mở, lượt **Đang xếp hàng / đang chạy**, request **Chờ yêu cầu khác**, và
**Token hôm nay / hạn mức ngày**.

**Bản tin** đếm request đã tạo, request đã merge, lượt duyệt đã quyết định,
lượt thử lại tự động, lượt đổi CLI và token đã quyết toán. Chọn **Khoảng thời
gian**: **24 giờ**, **7 ngày** hoặc **30 ngày**. Mỗi mục có các nguồn dẫn tới
project và request; tối đa 10 nguồn được hiển thị. Bản tin không gọi model.

Bản tin chưa tính request thất bại và đã hủy. Hai trạng thái này không có thời
điểm đáng tin cậy để đưa vào digest.

## 2. Chia lượt giữa các project

YuCrew dùng chung hàng đợi stage. Ở mỗi project, job thứ `n` đang chờ được
xếp theo `-(số job của project đang chạy + n)`. Worker tính lại ưu tiên ở nhịp
bảo trì và khi thêm job. Job đang chạy không bị đổi.

Toàn hệ thống có tối đa **3** chỗ sandbox. Một project có thể dùng cả ba chỗ
khi không project nào khác đang chờ. Khi project khác có job đến hạn, ưu tiên
của nó được tính lại và nó được nhận lượt kế tiếp.

## 3. Phụ thuộc giữa request

Phụ thuộc chỉ nối các request trong cùng một project. Mở request, bấm **Sửa** ở
phần **Quan hệ phụ thuộc**, chọn rồi lưu. Bạn chỉ sửa được trước khi request đó bắt đầu chạy; sau khi
có base hoặc stage run thì quan hệ đã bị khóa. Tối đa **20** request cần trước.
Request không thể phụ thuộc chính nó hoặc tạo vòng lặp.

Request sau giữ trạng thái `planning`, chưa có bước nào chạy và được đếm ở cột
**Chờ yêu cầu khác** của màn Manager; nó không giữ lượt sandbox và không giữ token. Khi request cần trước được merge, worker đồng
bộ repository, xác nhận base đã có SHA của merge rồi mới đánh thức request sau.
Nếu request cần trước bị hủy, request sau thành `blocked` với lý
do `dependency_cancelled`. YuCrew không tự bỏ phụ thuộc: hãy sửa lại phụ
thuộc trước rồi mới cho request chạy tiếp, vì còn chờ thì lệnh bị từ chối.

## 4. Cảnh báo xung đột

Ở cửa duyệt Plan, YuCrew so sánh plan của các request đang mở trong cùng
repository. Cảnh báo dựa trên các cặp `allowed_files` giao nhau và các file
nhạy cảm cùng loại: file khai báo thư viện, migration hoặc cấu hình công cụ. Cảnh báo
cũng chỉ rõ quan hệ phụ thuộc nếu có.

Đây chỉ là cảnh báo. YuCrew không khóa file và không tự chặn request vì
xung đột. Hãy xem lại phạm vi rồi quyết định ở cổng duyệt.

## 5. Tạm dừng tất cả

Trong project, bấm **Tạm dừng tất cả**. Hộp thoại xem trước liệt kê request,
revision và digest. Request đang chạy ghi **Dừng sau bước hiện tại**.

Các request đang hoàn tất merge hoặc close được báo riêng dưới **Các yêu cầu
này sẽ hoàn tất hợp nhất hoặc đóng trước**. Chúng có kết quả **Đang hoàn tất
hợp nhất** hoặc **Đang hoàn tất đóng**; không bị tạm dừng giữa thao tác đó.

Bấm **Xác nhận tạm dừng** chỉ khi danh sách đúng. Nếu danh sách đổi, báo
**Danh sách yêu cầu đã thay đổi. Hãy xem lại rồi xác nhận lần nữa.** và chưa ghi
gì. Nếu kết quả không rõ, bấm **Thử lại cùng yêu
cầu**. Kết quả có thể là **Đã tạm dừng** hoặc **Sẽ dừng sau bước hiện tại**.
Công việc đã xong vẫn được giữ. Dùng **Tiếp tục** trên từng request để tiếp tục;
không có thao tác tiếp tục cả project.

## 6. Nhận xét review → bản nháp

Trong **Góp ý tiếp theo**, mỗi nhận xét có nút **Tạo bản nháp**. YuCrew chỉ tạo
request nháp khi bạn bấm nút. Mỗi nhận xét chỉ tạo được một bản nháp;
tạo rồi thì nút đổi thành liên kết tới bản đó. Bản nháp không tự bắt đầu chạy. Hãy mở nó, sửa nếu cần rồi
bấm **Gửi bản nháp**.

## 7. Audit và Guardrails

**Nhật ký kiểm toán** (Audit) có phạm vi **Project này** hoặc **Toàn bộ hệ thống**. **Rào chắn** (Guardrails)
hiển thị luật, lượt thử thêm, quyết định cổng, request bị chặn và ba chỗ
sandbox trong 30 ngày. **Cài đặt** hiển thị cấu hình, model, công cụ nào đã cấu
hình và hạn mức mặc định; không hiện đường dẫn, tài khoản hay khóa. Phần **Đang
chạy** ở đầu trang **CLI và tài khoản** hiển thị stage, CLI, model, account và heartbeat hiện
tại.

Các màn này là chỉ đọc. Chỉ chủ sở hữu xem được toàn hệ thống, Settings và Đang
chạy; Guardrails và Audit theo project cần quyền project. Thay đổi hạn mức
token dùng trang **Chi phí**; xem
[Chi phí và hạn mức](cost-and-limits.md) và [Cài đặt và vận hành lần đầu](first-run.md).

Audit lọc theo request chỉ thấy dòng đã có request id. Event được ghi trước khi
hệ thống lưu request id không xuất hiện trong bộ lọc đó; hãy xem Audit theo
project hoặc theo thời gian.

## 8. Sự cố thường gặp

| Triệu chứng | Nguyên nhân | Làm gì |
| --- | --- | --- |
| Không thể sửa phụ thuộc | `dependency_locked` | Chỉ sửa trước khi có base hoặc stage run. |
| Không lưu được phụ thuộc | `dependency_limit`, `dependency_cycle`, `dependency_closed` | Giảm còn 20, bỏ vòng lặp hoặc chọn request chưa đóng. |
| **Tiếp tục** bị từ chối | `waiting_dependency` hoặc `dependency_cancelled` | Hoàn tất phụ thuộc; sau khi bị hủy, sửa lại phụ thuộc rồi bấm **Tiếp tục**. |
| **Thử lại** bị từ chối | `retry_limit` hoặc `budget_exhausted` | Kiểm tra Guardrails và Cost; không tự tăng giới hạn. |
| Request cần kiểm tra lại | `reconciliation_required` | Chờ đối soát rồi bấm **Thử lại**; không chạy thao tác bên ngoài. |
| Repository không sẵn sàng | `repository_disabled`, `read_required`, `clone_required` | Bật repository, cấp quyền đọc hoặc đồng bộ clone. |
| Runtime bị khóa | `probe_stale`, `version_changed`, `not_supported` | Chạy worker, kiểm tra CLI và chứng nhận ở trang **CLI và tài khoản**. |
| Lệnh duyệt hoặc **Tiếp tục** đã cũ | `approval_invalid`, `base_changed`, `stale_revision` | Mở lại bằng chứng, cập nhật base hoặc nạp revision mới rồi quyết định lại. |

**Bản cài mô phỏng cũ:** trước đây kết quả kiểm tra repository mô phỏng cũng được
ghi là của worker (`check_source="worker"`), nên YuCrew coi đó là repository
thật. Request sau sẽ chờ dù request cần trước đã merge, vì không có commit thật
để đối chiếu. Hãy đồng bộ lại repository; kết quả mới được ghi là `simulated` và
request chạy tiếp ở nhịp bảo trì sau đó.
