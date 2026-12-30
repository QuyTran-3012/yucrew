# ADR 0001: Engine, lượt ghi và runtime

Ngày: 2026-12-23. Ghi lại quyết định của spec; chưa chứng nhận runtime.

## 1. Postgres và Worker giữ trạng thái; Procrastinate giao job

Bối cảnh: API nhận yêu cầu và duyệt; Worker riêng chạy stage, thao tác Git và áp policy Manager. Spec dùng Postgres 17 cùng Procrastinate.

Quyết định: Postgres và Worker quyết định chuyển trạng thái; Procrastinate chỉ giao job. Framework agent nếu thử chỉ nằm trong một stage.

Hệ quả: API không chạy agent. Kết quả, trạng thái và sự kiện cần phát được chốt trong một giao dịch; giao lại job đã xong trả kết quả cũ.

## 2. Một lượt ghi mỗi request

Bối cảnh: Job có thể được giao lại; lượt cũ có thể mất heartbeat. Hai lượt không được cùng ghi kết quả của request.

Quyết định: Khóa theo request, kiểm trạng thái và số thế hệ trong DB. Chỉ lượt còn quyền được ghi checkpoint, công bố kết quả hoặc phát job kế.

Hệ quả: Cửa duyệt lưu trạng thái rồi nhả khóa. Trước khi thử lại phải thu hồi quyền lượt cũ, xác nhận container cũ đã dừng, cách ly diff dở và đối soát usage; không xác nhận được thì blocked. Các lần thử không dùng chung vùng ghi.

## 3. Runtime Python và CLI

Bối cảnh: Backend dùng FastAPI và Pydantic v2; Worker là process riêng. Agent chạy qua CLI được chọn.

Quyết định: Dùng runtime Python cho backend/Worker và runner chạy đúng CLI đã chọn. Tách xác thực CLI khỏi thực thi tool và mã dự án; chỉ bật tổ hợp CLI và môi trường đã qua kiểm chứng M0.

Hệ quả: Chỉ Worker có Docker socket và thực hiện thao tác Git cần quyền. Bộ điều khiển chuyển yêu cầu tool đã kiểm sang sandbox riêng từng request. K01 chưa triển khai runtime này.
