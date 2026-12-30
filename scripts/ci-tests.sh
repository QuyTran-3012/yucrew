#!/usr/bin/env bash
# One part of the backend tests, for CI: ci-tests.sh <0-5|boxes>. Every test file belongs to exactly one part.
set -euo pipefail
cd "$(dirname "$0")/.."
part=${1:?usage: ci-tests.sh <0-5|boxes>}
parts=6
if [[ $part == boxes ]]; then
  files=(backend/tests/{runtime,quality,design}/test_*.py)
else
  [[ $part =~ ^[0-5]$ ]] || { echo "usage: ci-tests.sh <0-5|boxes>" >&2; exit 2; }
  mapfile -t all < <(find backend/tests -name 'test_*.py' -printf '%s %p\n' | sort -k1,1nr -k2 | cut -d' ' -f2 |
    grep -vE '^backend/tests/(runtime|quality|design|conformance|fixtures)/|/k22/test_(a3|a3b|a3c|a3d|.*_runner|servers)\.py$')
  files=()
  for i in "${!all[@]}"; do if ((i % parts == part)); then files+=("${all[i]}"); fi; done
fi
printf '%s files\n' "${#files[@]}"
[[ -z ${CI_TESTS_LIST:-} ]] || { printf '%s\n' "${files[@]}"; exit 0; }
exec uv run --project backend pytest "${files[@]}" -q
