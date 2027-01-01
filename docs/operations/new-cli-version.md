# Thêm phiên bản CLI mới

Quy trình này dành cho Claude Code và Codex trên Linux. Bản chưa có trong danh sách sẽ bị khóa, không được bật và không được tính thành 0 token. Trang **CLI và model** hiện `cli_version_unknown`; `yucrew certify` cũng từ chối bằng mã này.

## Kiểm tra bản mới

1. Tải CLI từ trang chính thức của nhà cung cấp và cài theo hướng dẫn của họ.
2. Tìm đường dẫn binary:

   ```bash
   command -v claude
   ```

   Với Codex:

   ```bash
   command -v codex
   ```

3. Chạy kiểm tra ngoại tuyến với fake model của bộ conformance. Lệnh có thể cần Docker đang chạy và dùng các image đã có sẵn; không dùng tài khoản hay model thật.

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend python scripts/check-cli-version.py claude /duong/dan/claude
   ```

   Với Codex:

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend python scripts/check-cli-version.py codex /duong/dan/codex
   ```

   Khi đạt, lệnh in một mục JSON để người vận hành thêm. Nếu conformance lỗi, đầu ra liệt kê ca bị lỗi. Danh sách không tự đổi.

4. Thêm mục đó vào `backend/aegisflow/usage/cli_versions.json`, điền ngày thật và ghi chú format quan sát được. Chỉ dùng `claude-result-v1` hoặc `codex-turn-v1` nếu các dòng usage và kết quả kết thúc khớp format đó. Format mới cần thêm reader và test trước khi đăng ký.
5. Chạy các test parser và kiểm cấu hình:

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend pytest backend/tests/usage/test_parser.py -q -p no:cacheprovider
   ```

   ```bash
   UV_CACHE_DIR=.uv-cache uv run --project backend ruff check backend
   ```

6. Chứng nhận lại binary đã cài:

   ```bash
   ./yucrew certify claude
   ```

   Với Codex:

   ```bash
   ./yucrew certify codex
   ```

7. Mở trang **CLI và model**, đọc báo cáo, điều khoản và ngoại lệ, rồi bật phiên bản đã chứng nhận.

## Khi CLI tự cập nhật

Nếu CLI tự cập nhật, worker phát hiện phiên bản hoặc hash khác, dừng nhận lượt chạy mới và trang hiện lý do khóa. Lượt đang chạy theo xử lý dừng hiện có. Token usage thiếu chứng cứ không bị ghi thành 0. Chạy lại bước kiểm tra và chứng nhận cho binary mới.

## Quay lại phiên bản trước

1. Tắt CLI trên trang **CLI và model**.
2. Cài lại phiên bản trước từ nguồn chính thức của nhà cung cấp.
3. Kiểm tra binary bằng bước 3 và chứng nhận lại bằng `./yucrew certify claude` hoặc `./yucrew certify codex`.
4. Bật lại trên trang sau khi xem báo cáo và chấp nhận điều khoản cần thiết.

Nếu phiên bản trước đã có trong registry, kiểm tra conformance vẫn cần chạy lại vì hash binary đã đổi.
