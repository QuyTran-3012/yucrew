#!/usr/bin/env bash
# Pull the pinned base images and build the box images, as an installation does before its first request.
set -euo pipefail
cd "$(dirname "$0")/.."
grep -hoE '(^FROM |--from=)[^ ]+@sha256:[0-9a-f]{64}' deploy/runtime/{checks,node,sandbox}.Dockerfile |
  sed -E 's/^(FROM |--from=)//' | sort -u | xargs -n1 docker pull -q
# The image of the proxy is pinned in the test that drives the real Caddyfile.
docker pull -q "$(sed -nE 's/^IMAGE = "(caddy:.*)"$/\1/p' backend/tests/api/test_local_caddy.py)"
# Tests name the tag; the pinned digest is what it must mean.
docker tag "$(sed -nE 's/^FROM (node:22-slim@.*)$/\1/p' deploy/runtime/node.Dockerfile)" node:22-slim
uv run --project backend python - <<'PY'
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import ensure_image

for name in ("sandbox", "checks", "node"):
    print(name, ensure_image(Docker("ci-images"), name + ".Dockerfile"))
PY
