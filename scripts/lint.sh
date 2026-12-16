#!/usr/bin/env bash
# Static checks. Python always. Web with --web (or LINT_WEB=1).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

web=0
for arg in "$@"; do
  case "$arg" in
    --web) web=1 ;;
    -h|--help)
      echo "Usage: scripts/lint.sh [--web]"
      exit 0
      ;;
  esac
done
if [[ "${LINT_WEB:-0}" == "1" ]]; then
  web=1
fi

# Prefer uv; fall back to .venv/bin tools when uv is not on PATH.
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

echo "== ruff =="
py_tool ruff check .

if [[ "$web" == "1" ]]; then
  echo "== web eslint =="
  (cd web && npm run lint)
  echo "== web tsc =="
  # LayoutProps/PageProps live in .next/types; generate them before tsc on a fresh clone.
  (cd web && npx next typegen && npx tsc --noEmit)
fi

echo "lint ok"
