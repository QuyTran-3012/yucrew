# Tổ chức

Nhỏ: `playwright.config.ts` giữ project và timeout; `tests/auth.setup.ts` tạo state đăng nhập ở output tạm có quyền hạn chế; `tests/fixtures.ts` cấp và thu hồi dữ liệu; `tests/items.spec.ts` chứa luồng; page object cạnh spec khi hữu ích.

Lớn: `config/` giữ cấu hình; `tests/setup/` giữ login; `tests/flows/<flow>/` chứa spec, fixture và page object theo nghiệp vụ; `tests/shared/` giữ helper ổn định dùng chung; baseline đã duyệt ở `baselines/`. State đăng nhập và trace ở output tạm, không đưa vào source hay artifact công khai.

Chiều phụ thuộc: spec → fixture, page object, API helper → contract; page object không import spec hay fixture. Fixture cấp Page và sở hữu lifecycle. Tách khi hợp đồng hoặc vòng đời thay đổi độc lập; không tạo lớp cho mỗi click hay BasePage chỉ chuyển tiếp. Đây là đề xuất từ báo cáo `playwright.md`, mục SOLID và Cách tổ chức.
