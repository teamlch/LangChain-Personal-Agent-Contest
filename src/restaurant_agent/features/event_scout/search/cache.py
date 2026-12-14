"""검색 결과 하루 캐시 + 녹화된 결과(스냅샷) 재생.

- 하루 캐시: 같은 날 같은 검색은 다시 부르지 않는다. 날짜가 바뀌면 새로 검색.
    SEARCH_CACHE_DIR (기본 data/cache/search, git 에 안 올라감) / SEARCH_CACHE=off 로 끔
- 스냅샷: 하루 캐시 파일을 그대로 data/examples/event_scout/search_snapshots/<날짜>.json 에 커밋해 두면,
  AGENT_TODAY 를 그 날짜로 고정한 실행은 검색 키·비용 없이 같은 결과로 재현된다 (심사·데모·테스트).
    SEARCH_SNAPSHOT_DIR 로 위치 변경
  만들기: restaurant-agent search-snapshot 2026-12-15  (그날 캐시 → 스냅샷으로 복사)

키는 제공자와 무관하게 (분류, 검색어, 개수)로 정한다. 그래야 네이버로 녹화한 결과를
키가 없는 심사 환경(OpenAI 대체 검색)에서도 그대로 재생한다.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from restaurant_agent.core.config import PROJECT_ROOT
from restaurant_agent.features.event_scout.search.usage import today

_LOCK = threading.Lock()


def _path(env: str, default: str) -> Path:
    raw = os.getenv(env, "").strip()
    p = Path(raw) if raw else Path(default)
    return p if p.is_absolute() else PROJECT_ROOT / p


def cache_dir() -> Path:
    return _path("SEARCH_CACHE_DIR", "data/cache/search")


def snapshot_dir() -> Path:
    return _path("SEARCH_SNAPSHOT_DIR", "data/examples/event_scout/search_snapshots")


def enabled() -> bool:
    return os.getenv("SEARCH_CACHE", "on").strip().lower() not in ("off", "0", "false", "no")


def make_key(vertical: str, queries: list[str], limit: int) -> str:
    return json.dumps([vertical, [q.strip() for q in queries], limit], ensure_ascii=False)


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def get(key: str) -> tuple[dict, str] | None:
    """(저장된 응답, 출처) — 출처는 cache 또는 snapshot. 없으면 None."""
    if not enabled():
        return None
    day = today()
    with _LOCK:
        hit = _load(cache_dir() / f"{day}.json").get(key)
    if hit is not None:
        return hit, "cache"
    hit = _load(snapshot_dir() / f"{day}.json").get(key)
    if hit is not None:
        return hit, "snapshot"
    return None


def put(key: str, value: dict) -> None:
    if not enabled():
        return
    path = cache_dir() / f"{today()}.json"
    with _LOCK:
        data = _load(path)
        data[key] = value
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass  # 캐시 실패가 검색을 막지 않게


def save_snapshot(day: str) -> Path:
    """그날 캐시를 스냅샷으로 복사 (기존 스냅샷이 있으면 합침)."""
    src = _load(cache_dir() / f"{day}.json")
    if not src:
        raise FileNotFoundError(f"{day} 캐시가 없습니다: {cache_dir() / f'{day}.json'}")
    dst = snapshot_dir() / f"{day}.json"
    merged = {**_load(dst), **src}
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dst
