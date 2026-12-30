# Contributing

This page is for people who change YuCrew itself. To install and use it, start with the [README](README.md).

The notes below are in Vietnamese, like the rest of the developer documentation. In short: Python 3.12 with `uv` for the backend, Node 22 for the web console, a throwaway PostgreSQL started by `scripts/test-db.sh up`, and every command run from the repository root.

## Dành cho người phát triển

Backend dùng Python 3.12 và uv, bộ sinh TypeScript dùng Node 22. Cài dependency đã khóa:

```bash
uv sync --project backend --locked
npm --prefix web ci
```

Sau bước cài, các lệnh dưới chạy được khi không có mạng. Chạy từ gốc repo (test hook cần Git, Bash và jq trong PATH):

```bash
scripts/test-db.sh up
export YUCREW_TEST_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
UV_CACHE_DIR=.uv-cache uv run --project backend pytest backend/tests -q
UV_CACHE_DIR=.uv-cache uv run --project backend ruff check backend
UV_CACHE_DIR=.uv-cache uv run --project backend ruff format --check backend
UV_CACHE_DIR=.uv-cache uv run --project backend pyright -p backend
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.export_schemas --check
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.api.export_openapi --check
```

Sửa model hoặc YAML thì chạy lại `python -m aegisflow.export_schemas` (bỏ `--check`) và commit cả file sinh ra.

Xem [mục lục](context.md), [quy tắc](AGENTS.md) và [ADR 0001](docs/adr/0001-engine-and-writer.md). CI khai báo kiểm tra trên Ubuntu và Windows; chưa chạy trên CI.

API chạy local bằng test server (migration tự chạy trong server):

```bash
export YUCREW_TEST_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.testing.server --port 8100
```

Executor mô phỏng:

```bash
YUCREW_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test \
YUCREW_DATA_DIR=/tmp/aegisflow-artifacts \
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.orchestration.worker --loop
```

Web K02 có hai nguồn dữ liệu. Mặc định là fixture; `YUCREW_DATA_SOURCE=api`
là API mode. Từ `web/`:

```bash
npm run dev
npm run typecheck
npm run lint
npm run format:check
npm test
npm run test:api
npm run build
npm run e2e
npm run e2e:api
```

`YUCREW_DATA_SOURCE=api` cần console và API cùng một địa chỉ HTTPS, nên chạy cả
stack (server test, executor mô phỏng, web, Caddy) sau `npm run build`:

```bash
export YUCREW_TEST_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
scripts/e2e-stack.sh  # https://console.yucrew.localhost:18443, Ctrl-C để dừng và dọn
```

`npm run test:api` chạy bộ hợp đồng client với API thật; `npm run e2e:api` tự bật stack
trên rồi chạy Chrome qua HTTPS. `npm run e2e` dùng dữ liệu mô phỏng, cổng `E2E_PORT`
(mặc định 3100). Các bộ này dùng chung DB test: chạy lần lượt, không song song.

OpenAPI và types:

```bash
UV_CACHE_DIR=.uv-cache uv run --project backend python -m aegisflow.api.export_openapi --check
npm --prefix web run gen:api
```

Hướng dẫn cài máy đơn: [docs/operations/first-run.md](docs/operations/first-run.md), xem thêm [mục kiểm tra, quét và pull request nháp trên GitHub](docs/operations/first-run.md#kiểm-tra-quét-và-pull-request-nháp-trên-github) và [quản lý nhiều project](docs/operations/portfolio.md).

## Ngữ cảnh K07

Quyền của từng stage nằm ở `config/permissions.yaml`; skill và điều kiện chọn
skill nằm ở `config/skills.yaml`; prompt của stage nằm ở `prompts/stages/` khi
được cấu hình. Muốn đổi một quyền, skill hoặc prompt, sửa đúng file cấu hình đó,
chạy test context liên quan và kiểm tra lại digest/cấu hình trước khi chạy worker.
Không ghi stage id ở nơi khác và không đưa secret vào rule, skill hay prompt.
