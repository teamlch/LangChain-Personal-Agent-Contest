"""검색 사용량 기록 — 유료 검색이 실제로 몇 번 나갔는지 숫자로 확인하려고.

한 줄 = 제공자 호출 한 번 또는 캐시 적중 한 번.
  {"at", "day", "provider", "queries", "requests", "web_search_calls", "source"}
source: live(실제 호출) / cache(오늘 캐시) / snapshot(녹화된 결과)

경로: SEARCH_USAGE_LOG (기본 runs/search_usage.jsonl, git 에 안 올라감)
"""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from restaurant_agent.core.calendar import now_kst
from restaurant_agent.core.config import PROJECT_ROOT


def log_path() -> Path:
    raw = os.getenv("SEARCH_USAGE_LOG", "").strip()
    if not raw:
        return PROJECT_ROOT / "runs" / "search_usage.jsonl"
    p = Path(raw)
    return p if p.is_absolute() else PROJECT_ROOT / p


def today() -> str:
    """'오늘' (AGENT_TODAY 로 고정 가능, 기본은 한국 시간)."""
    return os.getenv("AGENT_TODAY", "").strip() or now_kst().date().isoformat()


def record(
    provider: str,
    queries: list[str],
    requests: int = 0,
    web_search_calls: int = 0,
    source: str = "live",
    **extra,
) -> None:
    row = {
        "at": now_kst().isoformat(timespec="seconds"),
        "day": today(),
        "provider": provider,
        "queries": queries,
        "requests": requests,
        "web_search_calls": web_search_calls,
        "source": source,
        **extra,
    }
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 기록 실패가 검색을 막지 않게


def summary(day: str | None = None) -> dict:
    """하루(기본 오늘) 동안의 검색 사용량 합계."""
    day = day or today()
    totals: Counter = Counter()
    by_source: Counter = Counter()
    path = log_path()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("day") != day:
                continue
            by_source[row.get("source", "live")] += 1
            if row.get("source", "live") == "live":
                totals[f"{row['provider']}_requests"] += row.get("requests", 0)
                totals[f"{row['provider']}_web_search_calls"] += row.get("web_search_calls", 0)
    return {"day": day, **dict(totals), "lookups_by_source": dict(by_source)}
