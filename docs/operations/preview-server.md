# Preview ở cửa duyệt

Preview chạy bằng tiến trình riêng, API chỉ ghi lease trong PostgreSQL. Chủ sở hữu
bật execution, khai cấu hình UI của repository và đặt `YUCREW_PREVIEW_INSTALL_ID`
giống nhau ở API và tiến trình preview. ID này dành riêng cho preview, không dùng ID
Docker của worker hay dịch vụ khác. Mặc định không khai ID là tắt; thiếu cấu hình UI
hoặc execution mô phỏng trả `preview_disabled`.

Từ gốc repository, với cấu hình database và data directory như worker:

```sh
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.design.preview_server
```

Gateway nghe `127.0.0.1:8102`, tắt access log. Caddy K06 phục vụ origin
`https://pv-<id>.localhost:8444`. Không cấp Docker cho API. Tiến trình chỉ dọn
container, network và volume mang đúng nhãn `aegisflow.install` của preview.
Khởi động lại đóng các lease cũ với `server_restarted`; SIGTERM/SIGINT đóng lease
và dọn tài nguyên. Không có cơ chế tự mở lại lease sau restart.

Lệnh owner `POST /api/v1/projects/{project}/requests/{request}/previews` cần
Idempotency-Key; phản hồi lệnh chứa `value.id`, `origin`, `token`, `expiresAt`.
Token chỉ xuất hiện trong phản hồi đầu sau commit. Gửi lại cùng khóa hoặc mở khi
đã có lease trả `token: null`. Muốn token mới: lấy ETag từ GET `previews/current`,
DELETE `previews/{id}` với If-Match và Idempotency-Key, rồi POST với khóa mới.
Mở bằng `origin + /__aegisflow/open?token=...`; gateway đổi token dùng một lần
thành cookie riêng origin. Không ghi URL mở, token hay cookie vào log.

Lease tối đa 30 phút, tối đa một lease mở mỗi gate run và hai mỗi bản cài.
`current` chỉ đọc trạng thái, lý do, hạn và mode; không trả token. `static_html`
là ý tưởng sẽ dựng lại khi code, không phải evidence route thật. Preview không
sửa artifact, baseline, báo cáo hay quyết định duyệt.

Nguồn Design là design_check được gate gắn digest, prototype và patch cùng lượt;
nguồn PR là browser_qa được evidence của gate trỏ trực tiếp bằng ID. Dựng lại
bằng cùng hàm tạo prototype/candidate rồi so SHA đã ghi trước khi chạy app.
Không lấy HEAD của nhánh. Gate/revision, phiên bản nguồn, request hoặc binding
không còn hiệu lực là từ chối ngay ở gateway; vòng phục vụ tiếp theo dọn app.
Schema hiện chưa có cờ archive cho project, nên dùng `repository_binding.archived_at`
và trạng thái ready của binding để thu hồi quyền.

Các kiểm thử race dùng hai kết nối và Barrier, có lock timeout. Kiểm thử
`test_current_query_explain_analyze` chạy EXPLAIN ANALYZE dạng JSON cho truy vấn
current có LIMIT 1; không ghi giá trị ID hoặc câu SQL vào báo cáo. Ca Docker dùng
fixture app K11, kiểm cookie console, token lần hai, root chỉ đọc, mạng internal,
kết nối ra ngoài bị chặn và không còn tài nguyên sau quyết định.

Bài học 2026-12-25: đường dẫn tuyệt đối của Unix socket có thể vượt giới hạn khi
chạy trong worktree dài. Relay dùng đường dẫn socket tương đối với thư mục chạy;
mount của Docker vẫn được resolve về thư mục do tiến trình tạo. Giữ nguyên thư mục
làm việc trong suốt vòng đời tiến trình.

Phiên kiểm tra ngày 2026-12-25 dùng Python 3.12.3, uv 0.13.9, pytest 9.2.0,
Ruff 0.17.8, Pyright 1.1.414, Uvicorn 0.58.0, Starlette 1.11.2,
HTTPX 0.29.0, SQLAlchemy 2.1.10, Node 22.23.5, npm 10.9.9 và
openapi-typescript 7.13.0. Không suy rộng hành vi socket/cookie sang phiên bản khác.
