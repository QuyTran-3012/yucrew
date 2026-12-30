# Tổ chức

Nhỏ: `prisma/schema.prisma`, `prisma/migrations/`, `prisma.config.ts`; `src/db/client.ts` tạo client; `src/users/` chứa truy vấn và use case; `src/generated/prisma/` là output sinh; `tests/` kiểm contract và database disposable.

Lớn: nhóm theo nghiệp vụ trong `src/`, mỗi nhóm giữ use case và repository; composition root nối client, adapter và các nhóm. Config CLI và migrations ở gốc ứng dụng sở hữu schema; test tích hợp ở `tests/integration/`.

Chiều phụ thuộc: route → use case → repository → client; domain không import singleton web. Truyền transaction client cho cả đơn vị nguyên tử. Tách theo invariant và vòng đời thực; không tạo lớp chỉ chuyển tiếp từng query. Đây là đề xuất, không phải cấu trúc bắt buộc của Prisma.
