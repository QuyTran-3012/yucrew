#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$root"
exec "$root/backend/.venv/bin/python" -m aegisflow.runtime.worker_container "$@"
