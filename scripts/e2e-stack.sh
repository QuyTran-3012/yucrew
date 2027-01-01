#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${YUCREW_TEST_DATABASE_URL:?YUCREW_TEST_DATABASE_URL is required}"
console_port=${E2E_CONSOLE_PORT:-18443}
api_port=${E2E_API_PORT:-18100}
web_port=${E2E_WEB_PORT:-13100}
origin="https://console.yucrew.localhost:${console_port}"
container="aegisflow-e2e-$$"
image='caddy:2.10.2-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d'
python3 - "$console_port" "$api_port" "$web_port" <<'PY'
import socket
import sys
sockets = []
try:
    for value in sys.argv[1:]:
        sock = socket.socket()
        sockets.append(sock)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # TIME_WAIT của lần chạy trước
        sock.bind(("127.0.0.1", int(value)))
except (OSError, ValueError, OverflowError):
    print("E2E port unavailable or invalid", file=sys.stderr)
    sys.exit(1)
finally:
    for sock in sockets:
        sock.close()
PY
worker_pid_file="${TMPDIR:-/tmp}/aegisflow-e2e-worker-${api_port}.pid"
work=$(mktemp -d)
mkdir -p "$work/data/timer" "$work/backups"
(
  umask 077
  printf '%s\n' "$YUCREW_TEST_DATABASE_URL" > "$work/database-url"
)
chmod 600 "$work/database-url"
printf '9999-12-31\n' > "$work/data/timer/backup"
printf '9999-12-31\n' > "$work/data/timer/retention"
pids=()
started_container=0
cleanup() {
  # Bỏ qua tín hiệu thứ hai, không thì việc dọn bị cắt giữa chừng.
  trap - EXIT
  trap '' INT TERM
  if (( started_container )); then
    local owned
    owned=$(docker ps -q --filter "label=aegisflow.install=$container" --filter "name=^/$container$" 2>/dev/null || true)
    if [[ -n "$owned" ]]; then docker stop --time 3 "$owned" >/dev/null 2>&1 || true; fi
  fi
  if ((${#pids[@]})); then
    for pid in "${pids[@]}"; do kill -CONT -- "-$pid" 2>/dev/null || true; done
    for pid in "${pids[@]}"; do kill -- "-$pid" 2>/dev/null || true; done
    # Playwright chỉ chờ 20 giây: tiến trình nào chưa dừng sau 8 giây thì buộc dừng.
    for _ in $(seq 40); do
      kill -0 "${pids[@]}" 2>/dev/null || break
      sleep 0.2
    done
    for pid in "${pids[@]}"; do kill -KILL -- "-$pid" 2>/dev/null || true; done
  fi
  rm -f "$worker_pid_file"
  rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
wait_http() {
  local url=$1 pid=$2
  local deadline=$((SECONDS + 40))
  until curl --noproxy '*' --silent --insecure --output /dev/null "$url"; do
    if ! kill -0 "$pid" 2>/dev/null || (( SECONDS >= deadline )); then
      printf 'E2E service failed to become ready\n' >&2
      tail -n 20 "$work"/*.log >&2 || true
      return 1
    fi
    sleep 0.2
  done
}
export UV_CACHE_DIR=${UV_CACHE_DIR:-.uv-cache}
setsid uv run --project backend python -m aegisflow.testing.server --port "$api_port" --console-origin "$origin" --data-dir "$work/data" >"$work/api.log" 2>&1 &
pids+=("$!")
wait_http "http://127.0.0.1:${api_port}/healthz" "${pids[-1]}"
YUCREW_TEST_DATABASE_URL=$YUCREW_TEST_DATABASE_URL YUCREW_DATABASE_URL=$YUCREW_TEST_DATABASE_URL YUCREW_DATA_DIR="$work/data" setsid uv run --project backend python -m aegisflow.testing.worker --loop >"$work/worker.log" 2>&1 &
pids+=("$!")
printf '%s\n' "${pids[-1]}" > "$worker_pid_file"
YUCREW_DATABASE_URL_FILE="$work/database-url" YUCREW_DATA_DIR="$work/data" YUCREW_BACKUP_DIR="$work/backups" setsid uv run --project backend python -m aegisflow.admin.timer >"$work/timer.log" 2>&1 &
pids+=("$!")
YUCREW_DATA_SOURCE=api setsid npm --prefix web run start -- -H 127.0.0.1 -p "$web_port" >"$work/web.log" 2>&1 &
pids+=("$!")
wait_http "http://127.0.0.1:${web_port}/login" "${pids[-1]}"
setsid docker run --pull never --rm --name "$container" --label "aegisflow.install=$container" --network host -e "YUCREW_CONSOLE_PORT=$console_port" -e "YUCREW_API_PORT=$api_port" -e "YUCREW_WEB_PORT=$web_port" -v "$PWD/deploy/Caddyfile:/etc/caddy/Caddyfile:ro" "$image" >"$work/caddy.log" 2>&1 &
pids+=("$!")
started_container=1
wait_http "${origin}/login" "${pids[-1]}"
printf 'E2E stack ready\n'
while :; do
  for pid in "${pids[@]}"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      printf 'E2E service exited\n' >&2
      exit 1
    fi
  done
  sleep 1
done
