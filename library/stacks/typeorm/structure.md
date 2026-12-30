# Tổ chức TypeORM

Project Node nhỏ: `src/database/options.ts` chứa cấu hình; `data-source.ts` tạo DataSource cho CLI; `migrations/` giữ DDL. Đặt entity và service cạnh feature trong `src/`, test tích hợp trong `tests/integration/`. Bootstrap sở hữu pool; CLI có vòng đời riêng.

NestJS nhỏ: giữ options và migrations như trên; mỗi feature đặt entity, service và module cùng nhau, đăng ký entity qua `TypeOrmModule.forFeature`. App module cấu hình DataSource; test tích hợp kiểm module và DB thật.

Project lớn: nhóm theo feature; mỗi feature có entity, service và test tích hợp, còn migrations và options thuộc database chung. Nghiệp vụ phụ thuộc cổng hẹp khi thật sự có nhiều adapter; adapter TypeORM triển khai cổng, bootstrap nối chúng. Truyền manager của transaction qua ranh giới ghi, không giấu nó trong singleton.

Tách khi query, chính sách hoặc adapter đổi độc lập; không dựng lớp chỉ chuyển tiếp cho một repository đơn giản. Cây này là đề xuất, không phải quy tắc bắt buộc.
