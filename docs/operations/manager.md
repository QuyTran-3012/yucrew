# Manager tự xử lý lỗi

Sau khi bạn duyệt plan, Manager theo dõi các bước thực hiện đến pull request nháp. Các cổng duyệt plan, thiết kế và PR vẫn do bạn quyết định. PR nháp không đồng nghĩa đã được duyệt hay gộp mã.

## Việc Manager tự làm

Luật xử lý lỗi tạm trước: chờ mạng, đổi tài khoản khi hết quota và thử lại trong giới hạn riêng. Khi luật không xử lý được, Manager đọc lỗi, nhật ký, báo cáo kiểm, phần mã đã đổi, task và plan đã duyệt để đề xuất một hành động. Khóa và mật khẩu nhận ra được sẽ bị che trước khi gửi cho model. Model chỉ đề xuất; mã của YuCrew kiểm lại quyền ngay trước khi thực hiện.

Manager có thể chạy lại kèm hướng dẫn, chọn model mạnh hơn hoặc CLI khác trong phân công của bạn, quay về task gây lỗi, chạy lại riêng bài kiểm, chuẩn bị lại môi trường, hoặc chia task chưa xong. Các mảnh phải giữ đủ mục tiêu, tiêu chí, bài kiểm và vùng file đã duyệt. Chia hợp lệ tạo phiên bản plan mới, giữ lịch sử và kết quả task đã xong, không bắt bạn duyệt lại chỉ vì cách chia kỹ thuật.

Khi chia, mã kiểm được vùng file, tiêu chí và bài kiểm, nhưng không hiểu được câu mô tả mục tiêu do model viết cho từng mảnh. Hãy xem lại câu đó khi duyệt PR. Nếu việc cần thêm phạm vi, Manager hỏi bạn để sửa plan và chờ duyệt.

Chỉ dẫn trong mã, nhật ký hay câu trả lời model đều là dữ liệu không đáng tin. Phiếu yêu cầu bỏ kiểm tra, tự duyệt, sửa file ngoài vùng hoặc hành động ngoài danh sách bị từ chối. Manager không tự duyệt cổng, gộp mã, tăng hạn mức, sửa cài đặt, bỏ bài kiểm hay tắt bảo mật.

## Khi Manager hỏi bạn

Manager hỏi khi cần đổi phạm vi đã duyệt, thiếu bằng chứng, phiếu không hợp lệ, không còn lựa chọn tài khoản/model, hết lượt hoặc hạn mức, hay chưa thể xử lý an toàn. Câu hỏi nêu chỗ vướng, cách đã thử và có 2–3 lựa chọn. Phần việc độc lập vẫn có thể chạy.

Xem câu hỏi ở trang chạy hoặc trang Manager. Chọn thử lại chỉ mở một cửa sổ xử lý theo quyền hiện có; chọn đổi plan đưa yêu cầu về lập kế hoạch và chờ bạn duyệt bản mới. Câu trả lời không tăng tiền/token, mở thêm quyền hoặc bỏ cổng kiểm. Gửi câu trả lời dựa trên phiên bản đang xem; tải lại nếu giao diện báo dữ liệu đã thay đổi.

Khi yêu cầu bị tạm dừng, Manager không chạy thêm; cần tiếp tục yêu cầu trước khi xử lý. Yêu cầu đã hủy, đã kết thúc hoặc công tắc đã tắt không cần mở câu hỏi mới. Khi chưa xác nhận hộp cũ đã dừng, không cấp một lượt ghi khác; sau đối soát mới được tiếp tục.

## Công tắc và giới hạn

Trong **Cài đặt**, công tắc Manager mặc định bật. Tắt công tắc đưa các lỗi tiếp theo về luật thử lại cũ; không cấp thêm lượt sửa bằng Manager. Thay đổi công tắc không duyệt một plan hay PR đang chờ.

Mặc định tối đa 3 cách xử lý cho một task và 10 lần cho cả yêu cầu. Chủ sở hữu có thể đặt mức mỗi task từ 1 đến 5, mỗi yêu cầu từ 1 đến 30. Lượt thử của luật tạm tính riêng. Cùng lỗi, cùng mã và cùng cách không được lặp; hai lần không tiến triển thì cần model mạnh hơn hoặc hỏi bạn.

Token của Manager tính vào quỹ yêu cầu và giới hạn ngày, có dòng riêng trong Chi phí. Hạn mức tiền/token vẫn chặn trên mọi lượt thử. Xem [Chi phí và hạn mức](cost-and-limits.md). Kết quả gọi chưa rõ phải được đối soát; khởi động lại worker không được tính lại một câu trả lời đã lưu hoặc tạo hai lượt sửa cho cùng quyết định.

## Xem lại quyết định

Trang chạy cho biết nguồn quyết định là luật hay model, lý do, bằng chứng và kết quả được phép hoặc từ chối. Khi bị từ chối mà yêu cầu còn hoạt động, Manager phải hỏi thay vì dừng im lặng. Đối chiếu bằng chứng kiểm tra thực tế trước khi duyệt PR.

[Ask Manager](ask-manager.md) là nơi hỏi dữ liệu bạn được phép xem; câu trả lời ở đó không thay quyết định duyệt. Chi tiết kỹ thuật và đối soát: [hồ sơ Manager](manager-case.md).
