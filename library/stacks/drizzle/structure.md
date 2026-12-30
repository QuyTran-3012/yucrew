# Tổ chức

Nhỏ: `src/db/schema.ts` khai bảng và quan hệ, `src/db/connection.ts` sở hữu pool; `src/repository.ts` truy vấn, `src/service.ts` điều phối; `drizzle/` giữ SQL, snapshot và journal; `tests/integration/` kiểm PostgreSQL.

Lớn: nhóm `src/<nghiep-vu>/{schema,repository,service}.ts`; connection chung, migration ở `drizzle/`, test theo nghiệp vụ trong `tests/integration/`. Service phụ thuộc port repository; adapter nhận executor transaction và schema; composition root nối pool. Không import service vào schema.

Tách khi chính sách, vòng đời hoặc biến thể thật khác nhau; giữ chung khi chỉ chuyển tiếp. Đây là đề xuất, không phải cấu trúc bắt buộc. Nguồn: báo cáo `drizzle.md`, mục Cách tổ chức và SOLID.
