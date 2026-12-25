#!/bin/sh
# Every quality gate, side by side. Usage: sh scripts/check.sh
set -u
cd "$(dirname "$0")/.."
uv sync --quiet --locked || exit 1
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT

run() { # name, command...
  name=$1; shift
  ("$@" >"$out/$name.log" 2>&1; echo $? >"$out/$name.code") &
}
run lint uv run --no-sync ruff check
run format uv run --no-sync ruff format --check
run types uv run --no-sync mypy
run unit uv run --no-sync pytest -m "not live and not integration"
run integration uv run --no-sync pytest -m "integration and not live" --ignore=tests/stories
run stories env ASKKDB_TEST_SLOT=_b uv run --no-sync pytest tests/stories
wait

status=0
for name in lint format types unit integration stories; do
  if [ "$(cat "$out/$name.code")" = 0 ]; then
    echo "ok    $name: $(tail -n 1 "$out/$name.log")"
  else
    status=1; echo "FAIL  $name"; cat "$out/$name.log"
  fi
done
exit $status
