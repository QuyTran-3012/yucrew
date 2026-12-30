#!/usr/bin/env bash
# Bật hoặc tắt Postgres dùng cho test (127.0.0.1:5436, database aegisflow_test).
set -euo pipefail

compose=(docker compose -p aegisflow-test -f "$(dirname "$0")/../deploy/compose.yaml" --profile test)

case "${1:-}" in
  up)
    "${compose[@]}" up -d db-test
    # -h 127.0.0.1: server tạm lúc khởi tạo chỉ nghe Unix socket, chưa tính là sẵn sàng.
    for _ in $(seq 60); do
      if "${compose[@]}" exec -T db-test pg_isready -q -h 127.0.0.1 -U aegisflow -d aegisflow_test; then
        echo "db-test ready on 127.0.0.1:5436"
        exit 0
      fi
      sleep 1
    done
    echo "db-test did not become ready" >&2
    exit 1
    ;;
  down)
    "${compose[@]}" down
    ;;
  *)
    echo "usage: $0 up|down" >&2
    exit 2
    ;;
esac
