# Số đo K07

Ngày đo: **2026-12-24**  
Commit: `a1f0c72af6d9af14c5665963781be23296a12acc`  
Lệnh:

```bash
UV_CACHE_DIR=.uv-cache uv run --project backend python backend/benchmarks/context_a1.py . --commit HEAD
```

Lần chạy trên chính repository này ghi nhận:

| Hạng mục | Kết quả |
| --- | ---: |
| Thời gian `build_pack` (hai lần chạy, máy đang tải việc khác) | 1746 và 3403 ms |
| Kích thước pack | 129929 bytes |
| Prefix chung của hai task `implement` | 58.38% |

Các token dưới đây là **ước lượng** theo quy ước K07: số byte UTF-8 chia 3 rồi làm
tròn lên. Chúng dùng mẫu đầu vào trong `backend/tests/context/test_compiler.py`,
không phải receipt của model thật.

| Stage LLM | Token ước lượng |
| --- | ---: |
| `intake` | 2959 |
| `plan` | 2897 |
| `reproduce` | 2433 |
| `ui_design` | 2540 |
| `ui_prototype` | 2850 |
| `implement` | 2368 |
| `review` | 2723 |
| `learn` | 2794 |

Prefix chung được tính trên số byte giống nhau ở đầu hai prompt `implement` của
mẫu test, chia cho prompt ngắn hơn. Đây là tỷ lệ byte, không phải tỷ lệ token của
nhà cung cấp.

Projection dùng hai mẫu output cố định tương ứng các ca kiểm thử projection:

| Mẫu | Raw bytes | Sau projection | Raw token ước lượng | Sau projection token ước lượng |
| --- | ---: | ---: | ---: | ---: |
| `middle-error-and-total` | 5040023 | 12414 | 1680008 | 4138 |
| `many-error-lines` | 600000 | 16335 | 200000 | 5445 |

Thời gian pack và số byte raw/sau projection là **đo trực tiếp** trong lần chạy.
Token và phần trăm prefix là số tính từ byte; K07 chưa có receipt model thật trong
benchmark này, nên không báo sai số so với receipt.
