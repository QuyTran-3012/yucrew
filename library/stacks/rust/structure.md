# Tổ chức

Một crate: `src/main.rs` ghép cấu hình, adapter và shutdown; `src/lib.rs` mở facade. Module `web` nhận HTTP, `service` chứa use case, `port` định nghĩa hợp đồng cần thiết, adapter lưu trữ triển khai port. `tests/` chứa integration test dùng API public.

Workspace nhiều crate khi cần ranh giới dependency hoặc phát hành độc lập: `crates/domain`, `crates/service`, `crates/web`, `crates/app`; integration test nằm trong `tests/` của crate tương ứng. Chiều phụ thuộc: app → web → service → domain; adapter → domain. Domain không import HTTP. `main` lắp adapter vào service.

Mặc định giữ module riêng tư, dùng `pub(crate)` trong crate và chỉ công khai facade cần thiết. Tách khi có hợp đồng, vòng đời hoặc nhu cầu tái sử dụng thực; giữ chung khi handler nhỏ và lớp mới chỉ chuyển tiếp. `pub(crate)` không tự cưỡng chế chiều import giữa module.

Nguồn: báo cáo `rust.md`, mục Cách tổ chức; truy cập 2026-12-27.
