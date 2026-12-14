"""에이전트 입력 이벤트.

대회 최소 요구: 이벤트 1개 이상 (실시간 연동 또는 로컬 이벤트 재생).
여기서는 JSONL 파일을 재생하는 방식을 기본으로 제공한다.

이벤트 type 은 기능별 접두사를 쓴다 (충돌 방지):
  - sales_ordering.*  : 기능 1 (예: sales_ordering.daily_sales_closed, sales_ordering.order_placed)
  - event_scout.*     : 기능 2 (예: event_scout.daily_scan)
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class Event(BaseModel):
    id: str = Field(description="중복 판단에 쓰는 고유 ID")
    type: str
    occurred_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)
    source: str = "replay"

    @property
    def feature(self) -> str:
        return self.type.split(".", 1)[0]

    def to_prompt(self) -> str:
        return (
            f"[이벤트] id={self.id} type={self.type} at={self.occurred_at.isoformat()}\n"
            f"payload={json.dumps(self.payload, ensure_ascii=False)}"
        )


def load_events(path: Path) -> list[Event]:
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            events.append(Event.model_validate_json(line))
    return sorted(events, key=lambda e: e.occurred_at)


def dedupe(events: Iterable[Event], seen_ids: set[str] | None = None) -> Iterator[Event]:
    """같은 id 의 이벤트는 한 번만 통과시킨다 (평가: 중복 건에는 개입하지 않음)."""
    seen = seen_ids if seen_ids is not None else set()
    for event in events:
        if event.id in seen:
            continue
        seen.add(event.id)
        yield event
