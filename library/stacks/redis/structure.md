## Project nhỏ
`src/connection.ts` sở hữu client và listener; `keys.ts` đặt tên key, TTL; `cache.ts`, `lock.ts`, `rate-limit.ts`, `stream-worker.ts` giữ từng thao tác. `test/integration/` kiểm Redis thật trên instance cô lập.

## Project lớn
Domain định nghĩa port nhỏ; use case phụ thuộc port, adapter Redis triển khai port; composition root ghép adapter và giữ vòng đời. Mỗi module chứa key, codec và policy liên quan; worker Stream có kết nối blocking riêng. Integration test kiểm TTL, lock, pending và lỗi trên Redis cô lập; double không thay thế test này.

Tách theo hợp đồng và vòng đời khi có nhiều nghiệp vụ hoặc adapter; không tạo class chỉ chuyển tiếp mỗi lệnh, không dựng registry khi chưa cần.
