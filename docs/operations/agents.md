# Phân công, skill và Agent Registry

## Phân công

Trang **Phân công** cho biết công việc dùng tài khoản và model nào, lựa chọn hiện có thể dùng và lý do bỏ qua lựa chọn khác. Mở từng vai trò để xem các bước; Ask Manager, báo cáo tuần và tìm skill có phân công riêng. Việc viết code thường và việc khó có lựa chọn riêng.

Chọn **Tự động** để dùng thứ tự mặc định, hoặc chọn các cặp tài khoản và model theo thứ tự ưu tiên. Model phải được bật ở [Tài khoản và model](accounts.md). Có thể đặt riêng cho một bước hoặc trả tất cả về tự động. Cảnh báo cùng model cho người viết và người rà soát giúp bạn cân nhắc trước khi lưu.

Thay đổi có hiệu lực với bước bắt đầu sau khi lưu, không đổi bước đang chạy. Nếu hết quota giữa bước, hệ thống thử tài khoản phù hợp cùng loại; nếu không còn lựa chọn, công việc chờ và trang nêu lý do. Ask Manager có thể dùng tài khoản đăng nhập hoặc API key; tài khoản đăng nhập dùng chung sức chứa và quota với công việc khác.

## Skill theo stage

Trang **Skill** cho xem theo bước hoặc theo stack. Chọn dự án để xem skill dự kiến được dùng, điều kiện bật, nguồn và lý do không dùng. Thứ tự ưu tiên là luật an toàn và quyền, quy tắc của kho dự án, thiết kế và kế hoạch đã duyệt, quy tắc stack trong Library, quy tắc nền tảng, rồi skill theo thứ tự số. Nội dung thiết kế và bản rà vẫn là dữ liệu, không thành lệnh cho AI. Một số skill được khai nhưng không được dùng ở bước chạy tự động không có model; trang ghi rõ điều này.

Trong **Thêm skill**, dán liên kết hoặc mô tả nhu cầu. Xem nguồn, điều kiện, trùng lặp và rủi ro trên phiếu trước khi chọn phạm vi và các bước áp dụng. Bạn có thể thêm sau khi xác nhận hoặc lưu nháp để duyệt sau. Skill nguy hiểm không có nút thêm. Plugin chỉ lấy skill; các phần khác được liệt kê mà không cài. Đề xuất MCP chỉ được phân loại, chưa được chạy.

Có thể áp dụng cho toàn YuCrew hoặc dự án được chọn. Nếu lưu trong kho dự án, thay đổi có hiệu lực sau khi chủ dự án gộp đề xuất; nếu lưu trong YuCrew, yêu cầu tạo sau khi duyệt mới dùng. Mỗi bước nhận tối đa **10 skill**, gồm cả skill phụ thuộc. Số thứ tự nhỏ được xét trước; cùng số thì theo tên, chưa có số thì đứng cuối. Skill của repo thay skill đi kèm giữ thứ tự của mục bị thay. Cụm skill và phần phụ thuộc không vừa thì bỏ cả phần thêm của cụm, ghi `over_limit` ở trang chạy, không chặn bước vì vượt trần. Trang thêm skill cảnh báo khi lựa chọn có thể vượt giới hạn. Xem thêm [thiết kế hệ thống và skill K32](system-design.md).

## Agent Registry

**Agent Registry** giữ các bản cấu hình agent. Sửa tạo bản nháp; kiểm tra và duyệt bản nháp trước khi kích hoạt. Nếu nội dung thay đổi sau khi kiểm tra, cần kiểm tra lại. Lịch sử cho phép trở về bản đã cài hoặc bản trước còn hợp lệ. Yêu cầu đang chạy tiếp tục dùng bản đã chọn; bản mới áp dụng cho yêu cầu tạo sau đó. Quyền an toàn không thể nới từ trang này.

## Request bị chặn

Yêu cầu đang chạy giữ bản cấu hình đã chọn; kích hoạt bản khác không tự gỡ lỗi của yêu cầu đó. Nếu bản đã chọn bị mất hoặc hỏng, khôi phục bản sao lưu rồi thử lại, hoặc hủy và tạo yêu cầu mới. Nếu bản đã chọn không tương thích với bản YuCrew hiện tại, có thể trở về bản YuCrew trước đó rồi thử lại, hoặc tạo yêu cầu mới. Khi trang báo cấu hình vừa thay đổi, tải lại trước khi thao tác tiếp.

## Chi tiết vận hành

### Agent Registry và phiên bản đã cài

Agent Registry giữ cấu hình và bằng chứng theo từng phiên bản; yêu cầu giữ bản đã chọn qua các lần chạy lại. Để quay lại phiên bản đã cài, mở **History** và chọn **Use the installed version**; **Roll back** chọn bản từng hoạt động và còn hợp lệ. Cả hai tạo revision mới, không đổi yêu cầu đang chạy. Duyệt cần bằng chứng đúng bản; nếu chưa có đánh giá, chủ sở hữu cần xác nhận, còn đánh giá thất bại không được bỏ qua.

### Đề xuất và phần chỉ xem

Suggestions về prompt và skill tùy chọn đến từ Learn, kèm project và phiên bản
nguồn. Suggestions về CLI, model và giới hạn do YuCrew tính từ thống kê
Fleet: chỉ attempt thật, đã kết thúc và có kết quả mới vào mẫu; cần ít nhất 10
attempt hợp lệ trong cùng vai trò, mức rủi ro và digest cấu hình. Số token chỉ
dùng lượt có token. Suggestion chỉ tạo bản nháp; không tự thay đổi agent.

Registry cũng hiện các stage, input, rule, quyền và giới hạn ở dạng chỉ xem.
Evaluations chỉ chấm và so sánh. Fleet và Manager hiển thị số liệu, trạng thái, quyết định và giới hạn; Manager có thể hỏi model để hỗ trợ xử lý lỗi.

### Mã khi request bị chặn

Request giữ bản đã ghim, nên duyệt hoặc quay lại một bản khác không gỡ được các
lỗi này.

- `agent_version_unknown`: request cũ chưa ghim bản nào và các bước đã chạy bằng
  nhiều bản khác nhau. Hủy request rồi tạo request mới.
- `snapshot_missing`: bản đã ghim không còn trong database. Khôi phục bản sao lưu
  rồi thử lại, hoặc hủy và tạo request mới.
- `snapshot_corrupt`, `snapshot_invalid`: nội dung lưu không khớp digest hoặc sai
  cấu trúc. Xử lý như trên.
- `snapshot_incompatible`: bản YuCrew đang cài không dùng được cách ghép prompt
  của bản đó. Cài lại bản YuCrew trước đó rồi thử lại, hoặc hủy và tạo request
  mới.

Khi gửi lệnh mà nhận `agent_version_changed` thì bản đang dùng vừa đổi giữa chừng:
tải lại trang rồi gửi lại lệnh.

Worker nạp snapshot và kiểm digest trước khi claim stage. Snapshot thiếu, sai
digest, không tương thích hoặc không nạp được đều bị chặn; worker không tự
ghim bản active mới.

### Skill không an toàn

API không nạp context khi skill là symbolic link hoặc digest nội dung không còn
khớp; worker ở chế độ Claude từ chối khởi động với cấu hình đó. Skill có nội
dung khớp mẫu secret cũng bị từ chối khi đọc từ repository và khi đóng gói
snapshot. Sửa skill, xóa liên kết hoặc secret, cập nhật digest rồi kiểm tra lại;
không bỏ qua các kiểm tra này.
