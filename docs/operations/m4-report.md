# Báo cáo M4: đánh giá và phát hành

- Commit: `f9a11f4889d71841d136eb79b1f364a3ab66da5c`, cộng phần K16 task 8 (test và tài liệu, không
  đổi `evals/`).
- Kết luận hiện tại: **chưa được phát hành profile nào.** Chưa có biên nhận, phụ thuộc và
  capability chưa được khai. Không có số đo từ lượt chạy thật.

Mọi số dưới đây lấy từ các lệnh ở mục [Làm lại](#làm-lại), chạy từ gốc repo.

## 1. Bảng phát hành (lệnh A)

Bảng đòi loại bằng chứng `simulated` cho cả 13 mã, nền tảng `linux`, `wsl`, `windows`. "Test" là
số test khác nhau đứng sau mã; một test có thể đứng sau nhiều mã. Không claim nào để trống test.
Đây là số test được **liệt kê**, không phải số đã đạt.

| Mã | Claim | Test | pytest | vitest | playwright |
| --- | ---: | ---: | ---: | ---: | ---: |
| P0-1 | 9 | 9 | 9 | 0 | 0 |
| P0-2 | 12 | 17 | 17 | 0 | 0 |
| P0-3 | 12 | 8 | 8 | 0 | 0 |
| P0-4 | 7 | 11 | 11 | 0 | 0 |
| P1-1 | 12 | 13 | 13 | 0 | 0 |
| P1-2 | 10 | 16 | 16 | 0 | 0 |
| P1-3 | 8 | 12 | 10 | 2 | 0 |
| P1-4 | 6 | 9 | 9 | 0 | 0 |
| P1-5 | 8 | 11 | 8 | 2 | 1 |
| P1-6 | 4 | 7 | 7 | 0 | 0 |
| P1-7 | 8 | 7 | 7 | 0 | 0 |
| P1-8 | 6 | 8 | 6 | 2 | 0 |
| P1-9 | 4 | 3 | 3 | 0 | 0 |

Cả bảng: 126 test khác nhau (119 pytest, 6 vitest, 1 playwright).

Lệnh B (không có biên nhận) trả mã thoát 1: mọi test `missing`; phụ thuộc `K10`, `K11`, `K12`,
`K13`, `K18` và capability `workflows`, `preview`, `usage`, `dependencies`, `claude-code`, `codex`
đều `missing`.

## 2. Bộ ca (lệnh C, D)

62 ca, tất cả loại `contract`: 36 `train`, 26 `holdout`. Theo nhóm: 26 `accept`, 22 `bad_input`,
14 `forbidden`. `cases --check` đạt. Đủ 19 stage của registry và 6 workflow.

| Stage | accept | bad_input | forbidden |
| --- | ---: | ---: | ---: |
| intake, context_pack, implement, learn, review, scaffold_code, scaffold_plan, security, ui_design, browser_qa, design_check, reproduce | 1 | 1 (review: 2) | 1 |
| plan | 1 | 2 | 1 |
| verify | 2 | 2 | 0 |
| gate_pr | 1 | 1 | 1 |
| gate_design, gate_plan, open_pr, ui_prototype | 1 | 1 | 0 |

Mỗi workflow (`small-change`, `feature`, `bugfix`, `refactor`, `ui-feature`, `scaffold`) có đúng
một ca `accept`. `learn` chỉ có bằng chứng hợp đồng.

## 3. Ba loại bằng chứng, không gộp

| | contract | simulated (CLI giả) | live |
| --- | --- | --- | --- |
| Ca trong bộ | 62 | 0 | 0 |
| Kết quả ở commit này | 62/62 đạt (lệnh D) | 25/25 test sự cố đạt (lệnh E), không phải ca trong bộ | chưa đo |
| Mã phát hành đòi loại này | 0 | 13 | 0 |
| Biên nhận | chưa có | chưa có | chưa có |

Test sự cố gồm sáu kịch bản (bình thường, chết trước khi commit, job giao lại, hủy giữa chừng,
base đổi trước khi push, base đổi sau PR) và các bản cố ý hỏng để chứng minh oracle bắt được lỗi.

## 4. So với AI Office, Ruflo và ECC

| Hệ | Kết quả | Cần gì để đo |
| --- | --- | --- |
| AI Office | chưa đo | Bản xuất NDJSON chỉ đọc; khoảng 30 ca thật trên hai repo, ghép cặp theo base, tiêu chí, phạm vi, môi trường, bộ kiểm; token của mọi lượt; tài khoản cho lượt chạy thật. Nhập bằng `import_command --office --cohort` ([hướng dẫn](evaluation.md)) |
| Ruflo | chưa đo | Không chạy trong gói này (V12). Cần cài và chạy đúng cùng bộ ca trong sandbox |
| ECC | chưa đo | Như trên. Số trong bản review chỉ minh họa, không nhập |

## 5. Chủ dự án còn phải quyết

1. Cung cấp bản xuất AI Office, 30 ca thật và tài khoản cho lượt chạy thật, hay bỏ đối chứng.
2. Chạy bộ test của bảng phát hành trên commit sạch để tạo biên nhận, và khai `dependencies`,
   `capabilities`.
3. Đổi cách cài để API đọc được commit (bản `git archive` hiện luôn báo `current:commit`), hoặc
   ghi commit vào bản cài. Chưa đổi thì không kích hoạt được trên bản cài.
4. Có cần lệnh bỏ chọn version hay không (hiện không có).
5. Có phát hành profile nào không, sau khi đủ bằng chứng.

## Làm lại

**A. Test sau mỗi mã**

```bash
uv run --project backend python - <<'PY'
import collections, yaml

m = yaml.safe_load(open("evals/release/matrix.yaml"))
every = set()
for e in m["entries"]:
    tests = {(t["suite"], t["id"]) for c in e["claims"] for t in c["tests"]}
    every |= tests
    by = collections.Counter(s for s, _ in tests)
    print(e["code"], e["required_evidence"], len(e["claims"]), len(tests), dict(by),
          "claim trống:", sum(not c["tests"] for c in e["claims"]))
print(len(every), collections.Counter(s for s, _ in every))
print(m["dependencies"]["linux"], m["capabilities"]["linux"])
PY
```

**B. Bảng phát hành khi chưa có biên nhận**

```bash
printf '{"current":{"profile":"linux","commit":"%s","image_digest":"unknown","clis":{"claude":"unknown"}},"receipts":[],"dependencies":{},"capabilities":{}}' \
  "$(git rev-parse HEAD)" > /tmp/facts.json
uv run --project backend python -m aegisflow.evaluation.release --matrix evals/release/matrix.yaml --facts /tmp/facts.json
```

**C. Kiểm bộ ca**

```bash
uv run --project backend python -m aegisflow.evaluation.cases --check
```

**D. Đếm ca và chạy ca hợp đồng (không cần database)**

```bash
uv run --project backend python - <<'PY'
import collections
from pathlib import Path
from aegisflow.evaluation.cases import load_cases, load_oracle, score_case
from aegisflow.evaluation.contract_runner import run_contract_case
from aegisflow.orchestration.registry import load_registry

registry = load_registry(Path.cwd())
cases = load_cases(Path.cwd()).cases
count = collections.Counter
print(len(cases), count((c.case.evidence_kind, c.case.split) for c in cases))
print(count(c.case.category for c in cases))
for key, n in sorted(count((c.case.stage or "workflow:" + c.case.workflow, c.case.category) for c in cases).items()):
    print(*key, n)
print("stage thiếu ca:", set(registry.stages) - {c.case.stage for c in cases}, len(registry.stages), len(registry.workflows))
print("đạt:", count(score_case(run_contract_case(c, registry), load_oracle(c)).passed for c in cases))
PY
```

**E. Test sự cố trên engine (cần `YUCREW_TEST_DATABASE_URL`)**

```bash
uv run --project backend pytest --rootdir=. -q backend/tests/evaluation/test_regression.py \
  backend/tests/evaluation/test_regression_scenarios.py
```
