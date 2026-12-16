#!/usr/bin/env bash
# Merge / submit gate. lint + pytest. --full also runs web lint/tsc/build.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

full=0
for arg in "$@"; do
  case "$arg" in
    --full) full=1 ;;
    -h|--help)
      echo "Usage: scripts/program_gate.sh [--full]"
      exit 0
      ;;
  esac
done

if [[ "$full" == "1" ]]; then
  "$ROOT/scripts/lint.sh" --web
else
  "$ROOT/scripts/lint.sh"
fi

py_tool() {
  local tool="$1"
  shift
  if command -v uv >/dev/null 2>&1; then
    uv run "$tool" "$@"
  elif [[ -x "$ROOT/.venv/bin/$tool" ]]; then
    "$ROOT/.venv/bin/$tool" "$@"
  else
    echo "missing $tool (install with: uv sync)" >&2
    exit 1
  fi
}

echo "== pytest =="
py_tool pytest

if [[ "$full" == "1" ]]; then
  echo "== web build =="
  (cd web && npm run build)
fi

echo "program-gate ok"
