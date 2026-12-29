#!/bin/bash
# Builds and runs every test. Exits non-zero if anything fails.
set -uo pipefail
cd "$(dirname "$0")/.."
uv sync -q || exit 1
failed=0
pids=()
uv run -q xito build -o build/xitoapi_app tests/xitoapi_app/app.py & pids+=($!)
uv run -q xito build examples/shop.py & pids+=($!)
for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
[ $failed = 0 ] || { echo "FAIL build"; exit 1; }
for t in rewrite_test xitoapi_test; do uv run -q python tests/$t.py || failed=1; done
exit $failed
