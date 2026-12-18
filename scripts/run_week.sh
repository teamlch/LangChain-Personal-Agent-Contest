#!/usr/bin/env bash
# 사장님 1주일(12/15~12/20, 팀 이벤트 32건)을 한 매장 상태로 이어서 실제 모델로 돌린다.
# .env 의 모델 키를 쓴다. 매번 빈 상태 폴더에서 시작하므로 여러 번 돌려 결과를 비교할 수 있다.
#
#   ./scripts/run_week.sh            # runs/week_<시각>/ 에 결과, 끝나면 채점표 출력
#   ./scripts/run_week.sh runs/w2    # 결과 폴더 직접 지정
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

OUT="${1:-runs/week_$(date +%Y%m%d_%H%M)}"
STATE="$OUT/state"
rm -rf "$STATE"
mkdir -p "$STATE"

export LANGSMITH_TRACING="${LANGSMITH_TRACING:-false}" AUTOPILOT=off \
  SHIFT_SCHEDULER_DATA_DIR=data/examples/282brunch/agent/shift_scheduler \
  SALES_ORDERING_DATA_DIR=data/examples/282brunch/agent/sales_ordering/demo_1216 \
  STORE_TWIN_DATA_DIR=data/examples/282brunch \
  OWNER_PROFILE_PATH=data/examples/owner_profile.json \
  SHIFT_SCHEDULER_STATE_DIR="$STATE/shift" STORE_TWIN_STATE_DIR="$STATE/twin" \
  ORDER_DRAFTS_DIR="$STATE/order_drafts" CALENDAR_PATH="$STATE/calendar.json" \
  OWNER_NOTES_PATH="$STATE/owner_notes.json" SEARCH_USAGE_LOG="$STATE/search.log"

uv run python scripts/demo_day.py data/examples/282brunch/demo_week/scenario.json --out "$OUT"
uv run python scripts/score_runs.py "$OUT" | tail -4
echo "결과: $OUT/summary.md  (제출본과 비교: runs/submitted/week/summary.md)"
