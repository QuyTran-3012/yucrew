# CLI thứ hai: Codex

Chi tiết thêm tài khoản, Check, quota và model ở [CLI và tài khoản](accounts.md).

Codex mặc định tắt. Chủ sở hữu chọn một cách xác thực cho tài khoản worker: khóa API
OpenAI hoặc đăng nhập ChatGPT bằng thiết bị. Một tài khoản chỉ có một trong hai; không
đặt khóa và file đăng nhập cùng lúc. Khi dùng đăng nhập ChatGPT, chỉ chạy một lượt
Codex tại một thời điểm vì lượt chạy có thể làm mới và ghi lại thông tin đăng nhập.

## Cài và chứng nhận

Cài binary Codex ở đường dẫn worker đọc được, không cho worker sửa binary. Kiểm tra
đường dẫn và phiên bản bằng chính binary đã cài:

```bash
/usr/local/bin/codex --version
```

Đặt đủ ba giá trị trong `/etc/aegisflow/worker.env`:

```text
YUCREW_CODEX_PATH=/usr/local/bin/codex
YUCREW_CODEX_MODEL_CHEAP=<model-id>
YUCREW_CODEX_MODEL_STRONG=<model-id>
```

Thiếu đường dẫn hoặc một model sẽ làm cấu hình Codex không đầy đủ. Dùng một model đã được nhà cung cấp cấp quyền.
Khởi động lại worker sau khi cập nhật cấu hình.

Chứng nhận chạy binary thật với model giả, không cần đăng nhập và không gọi model bên
ngoài. Chọn profile Codex để chạy cả kiểm tra từ chối resource:

```bash
install -d -o aegisflow-worker -g aegisflow -m 0700 /var/lib/aegisflow/certification
(cd / && runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.runtime.conformance --cli /usr/local/bin/codex --profile codex-linux --out /var/lib/aegisflow/certification)
cat /var/lib/aegisflow/certification/report.md
admin runtime-certify --report /var/lib/aegisflow/certification/report.json
```

Chỉ bật khi báo cáo có trạng thái `certified`. Codex luôn phơi ra ba công cụ MCP
resource dư: `list_mcp_resources`, `list_mcp_resource_templates` và
`read_mcp_resource`. Broker không công bố resource/template và từ chối mọi yêu cầu
đọc resource. Ngoại lệ `codex-mcp-resources` ghi nhận chính xác ba công cụ dư này;
nếu chấp nhận cách ly đó, bật bằng lệnh:

```bash
admin runtime-enable --profile codex-linux --accept-terms --accept-exception codex-mcp-resources
```

Để agent dùng công cụ `code_map`, chạy lại bộ chứng nhận Codex ở trên bằng binary
đang dùng, nhập báo cáo mới và bật lại profile với ngoại lệ như trên. Báo cáo mới
phải có mục `code-map-tool` đạt; báo cáo cũ vẫn dùng được cho lượt không có công cụ
này. Công cụ chỉ hiện khi `code_map_prompt` bật và bản đồ đúng commit sẵn sàng.

`--accept-terms` xác nhận chủ sở hữu đã kiểm tra điều khoản hiện hành của nhà cung cấp.

## Tài khoản

Thêm và quản lý tài khoản tại **Workspace → CLI và tài khoản**. Chọn **Đăng nhập
ChatGPT** hoặc **Codex API key**. Không cần đặt credential trong biến môi trường hay dùng lệnh để thêm tài
khoản; CLI và lệnh quản trị chỉ cài, chứng nhận và bật profile.

## Thu hồi và xử lý sự cố

Tắt Codex hoặc xóa tài khoản cục bộ bằng các lệnh sau:

```bash
admin runtime-disable --profile codex-linux
admin account-revoke --account '<account-id>'
```

Thu hồi cục bộ xóa thông tin tài khoản khỏi máy. Với khóa API, thu hồi khóa thêm ở
OpenAI; với đăng nhập ChatGPT, đăng xuất/thu hồi quyền tại tài khoản ChatGPT nếu cần.

`quota` nghĩa CLI trả lỗi quota có cấu trúc. Khi hết quota, stage đã chạy chỉ đổi
sang tài khoản khác của Codex; nó không đổi sang Claude. Nếu không còn tài khoản
Codex khả dụng, stage chờ và tự thử lại theo lịch. `auth` nghĩa credential thiếu, hết hạn hoặc bị từ
chối; kiểm tra loại credential, quyền và cấu hình tài khoản rồi cấp lại. `budget` là
ngân sách token đã hết, không phải lỗi đăng nhập hay quota.

Sự cố `cli_quota` cho biết mọi tài khoản đã bật và đã đăng nhập của CLI ghi trong sự cố đều hết quota.
Đợi hạn mức được khôi phục hoặc cấp thêm hạn mức ở nhà cung cấp; hệ thống sẽ tự thử lại theo lịch.
`cli_auth` cho biết CLI không thể xác thực; sửa hoặc
thay credential, kiểm tra cấu hình worker rồi bấm thử lại ở request bị chặn. Sự cố tự đóng
khi nguyên nhân không còn.

Mỗi phiên bản CLI mới phải được chứng nhận lại trước khi bật. Bộ đọc usage chỉ nhận
các phiên bản có parser đã biết. Nếu gặp phiên bản Codex chưa có trong
`backend/aegisflow/usage/parser.py`, thêm entry sau khi ghi lại mẫu JSONL của phiên
bản đó và kiểm chứng usage/refusal bằng mẫu; không đoán cách tính token từ output.
