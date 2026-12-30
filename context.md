# Mục lục AegisFlow

- [README.md](README.md): phạm vi và lệnh kiểm tra.
- [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md): quy tắc agent và import.
- [memory.md](memory.md): bài học có ngày.
- [backend/aegisflow/usage/](backend/aegisflow/usage/): sổ token, giữ chỗ, tất toán và đối soát theo quỹ (K05).
- [backend/pyproject.toml](backend/pyproject.toml), [backend/uv.lock](backend/uv.lock): cấu hình Python và dependency đã khóa.
- [.claude/settings.json](.claude/settings.json): quyền đọc và hook.
- [.claude/hooks/block-secrets-on-commit.sh](.claude/hooks/block-secrets-on-commit.sh): chặn secret trước commit.
- [backend/tests/test_hook.py](backend/tests/test_hook.py): kiểm thử hook thật.
- [.github/workflows/ci.yml](.github/workflows/ci.yml): kiểm tra Ubuntu và Windows.
- [ADR 0001](docs/adr/0001-engine-and-writer.md): engine, lượt ghi và runtime.
- [ADR 0002](docs/adr/0002-console-proxy.md): Caddy, HTTPS nội bộ và SSE.
- [docs/operations/first-run.md](docs/operations/first-run.md): cài đặt, nâng cấp và vận hành một máy; [kiểm tra, quét và pull request nháp trên GitHub](docs/operations/first-run.md#kiểm-tra-quét-và-pull-request-nháp-trên-github).
- [docs/operations/k04-traces.md](docs/operations/k04-traces.md), [k04-measurements.md](docs/operations/k04-measurements.md): dấu vết các bước và số đo của worker.
- [docs/operations/k05-measurements.md](docs/operations/k05-measurements.md): số đo worker sau khi có sổ token.
- K06: `backend/aegisflow/runtime/`: `docker` (nhãn, lỗi), `sandbox`, `network`, `spool`, `supervisor`, `controller`, `broker`, `binding`, `gates`, `claude_adapter`, `run_usage`, `preview`, `cleanup`, `conformance`; `deploy/runtime/`: image; `backend/tests/conformance/`: ca chứng nhận và đối chứng.
- [ADR 0003](docs/adr/0003-runtime-isolation.md), [k06-measurements.md](docs/operations/k06-measurements.md): cách ly runtime và số đo.
- K04: `backend/aegisflow/orchestration/`: `worker` (vòng chạy), `relay` (outbox sang job), `claim`, `execute`, `commit`, `recovery`, `attempts` (bộ đếm), `schedule`, `health`.
- K01: `backend/aegisflow/contracts/`, `backend/aegisflow/orchestration/registry.py`, `workflows/stages.yaml`: hợp đồng và registry.
- K01: `backend/aegisflow/export_schemas.py`, `contracts/schemas/`, `contracts/manifest.json`, `web/src/generated/contracts.ts`: đầu ra sinh tự động.

- K02: `web/src/app/`, `web/src/components/ui/`: khung Next.js, token và thành phần giao diện.
- K02: `web/e2e/`, `web/playwright.config.ts`, `web/vitest.config.ts`: kiểm thử trình duyệt và thành phần.
- K02: `web/public/brand/`: bộ nhận diện được sao chép từ nguồn thiết kế.
- `.agent-kit/ROUTER.md`, `.agent-kit/lock.json`: danh sách skill do agent-kit quản lý; đổi bằng `agent-kit add/remove`.
- `skills/builtin/`: skill mà các stage của app dùng, kèm nguồn và giấy phép; khai ở `config/skills.yaml`.
- `.claude/skills/`: skill của dự án (Codex và Antigravity đọc qua `.agents/skills`). `.githooks/pre-commit`: quét secret khi commit ngoài Claude Code.
- `.graphifyignore`, `graphify-out/` (không vào Git): sơ đồ code của Graphify, cách dùng ở mục Graphify trong [AGENTS.md](AGENTS.md).

## K03: lệnh phát triển

```bash
scripts/test-db.sh up
export YUCREW_TEST_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.testing.server --port 8100
YUCREW_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test YUCREW_DATA_DIR=/tmp/aegisflow-artifacts UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.execution.fake --loop
npm --prefix web run dev  # dữ liệu mô phỏng
scripts/e2e-stack.sh  # cả stack qua HTTPS, cần build web trước
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.api.export_openapi --check
npm --prefix web run gen:api
npm --prefix web run test:api
npm --prefix web run e2e:api
```

`test:api` chạy các kiểm thử API; `e2e:api` chạy E2E API qua HTTPS.
