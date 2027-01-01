# E7 · Skill cho hai bước thiết kế

Đo ngoại tuyến ngày 2027-01-01 trên nền revision `1c3f43840d888bd17703a3a0844818b17dc59cae`, bằng Python 3.12.3 và bộ đếm `aegisflow.context.estimate.estimate`: `(số byte UTF-8 + 2) // 3`. Không chạy model. Đã đo cấu hình ứng viên trong thư mục tạm trước khi bật cấu hình trong repo. Số liệu chi tiết, gồm SHA-256 từng skill, ở [design-skill-sizes.json](design-skill-sizes.json).

Chạy lại từ gốc repo:

```bash
UV_CACHE_DIR=.uv-cache uv run --offline --no-sync --project backend python -m aegisflow.evaluation.design_skill_size
```

Phép đo dùng resolver, compiler, prompt stage và kho skill thật. Hai nhánh giữ nguyên yêu cầu, stack, prompt và cửa sổ; nhánh đối chứng chỉ bỏ danh sách skill. Không thêm schema đầu ra hay artifact vào fixture để cô lập phần tăng do skill. `prompt_delta` là chênh lệch token ước lượng của prompt đã biên dịch. `file_tokens` cộng bộ đếm trên từng file trong toàn bộ thư mục skill, kể cả LICENSE và references; đây là dự toán nếu đọc hết một lần, không phải số token CLI thực dùng. `total_added` là tổng hai phần; không gồm đầu ra model, lần đọc lại hay retry. Tổng từng mục có thể lệch một token so với đếm cả prompt do làm tròn.

| Skill | Token giới thiệu | Token mọi file | Số file |
|---|---:|---:|---:|
| codebase-design | 40 | 3283 | 3 |
| senior-architect | 56 | 13867 | 4 |
| architecture-patterns | 58 | 8085 | 3 |
| api-design-principles | 57 | 13568 | 7 |
| supabase-postgres-best-practices | 73 | 21034 | 37 |
| mongodb-schema-design | 54 | 15728 | 7 |
| mysql-patterns | 49 | 3571 | 2 |
| redis-core | 39 | 2174 | 3 |
| documentation-and-adrs | 53 | 4246 | 3 |

| Bước / dữ kiện | Tăng prompt | Đọc mọi file | Tổng tăng |
|---|---:|---:|---:|
| system_design / delta nhỏ, không đổi API hay dữ liệu | 93 | 7529 | 7622 |
| system_design / delta lớn, đổi API | 207 | 29182 | 29389 |
| system_design / full, đổi API và PostgreSQL | 335 | 64083 | 64418 |
| system_design / full, đổi API và MongoDB | 316 | 58777 | 59093 |
| system_design / full, đổi API và MySQL | 311 | 46620 | 46931 |
| system_design / full, đổi API và Redis | 300 | 45223 | 45523 |
| system_design_review / delta nhỏ hoặc lớn | 96 | 16851 | 16947 |
| system_design_review / full, đổi API và PostgreSQL | 227 | 45970 | 46197 |
| system_design_review / full, đổi API và MongoDB | 208 | 40664 | 40872 |
| system_design_review / full, đổi API và MySQL | 202 | 28507 | 28709 |
| system_design_review / full, đổi API và Redis | 193 | 27110 | 27303 |

Cấu hình bật theo yêu cầu E7: bước thiết kế dùng thứ tự codebase → senior (full) → architecture (full hoặc lớn) → API (đổi API) → database (đổi dữ liệu, đúng driver) → ADR. Bước rà dùng codebase → architecture (full) → API → database đúng driver, không đòi cờ đổi API hay dữ liệu. Các database cùng bậc xếp theo chữ cái. Không suy PostgreSQL từ SQLAlchemy hay Prisma vì hai gói này hỗ trợ nhiều engine. Ở bước thiết kế, dữ kiện chưa biết không chọn skill có điều kiện và ghi `facts_unknown`; nhãn backend rộng không thay thế dữ kiện intake.

Dùng lại cơ chế trần 10 và ưu tiên hiện có: tính cả phần phụ thuộc, bỏ cả cụm không vừa, giữ thứ tự khi repo thay skill, để skill chưa có thứ tự ở cuối. Resolver đưa skill bị bỏ cùng `over_limit` vào `manifest.skipped`, là dữ liệu của trang chạy. Kiểm thử E7 ép tràn ở cả hai stage, kiểm manifest và đường chụp thư mục skill thực; thay riêng biên Docker để không chạy model. Các bài S1 tiếp tục kiểm cụm phụ thuộc, cùng bậc và tương thích snapshot cũ.

Tiêu chí bàn giao: điều kiện chọn/không chọn và thứ tự đúng bảng kế hoạch, không chọn nhầm engine, đủ dấu vết vượt trần, đóng gói được trên bản cài sạch, phép đo lặp lại được, các gate của brief đạt. Hai skill browser_qa và các stage cũ giữ nguyên cách gắn. E7 chỉ chứng minh dung lượng và luật chọn; không suy ra mức giảm lỗi, chi phí model thực hay số vòng sửa từ phép đo này.
