"""기능 사이 일 넘기기: 한 기능이 찾은 일을 다른 기능의 '들어온 일'로 보낸다.

받은편지함(runs/inbox.jsonl)에 이벤트 한 줄을 넣으면 자동 실행기(web/autopilot.py)가 집어
그 기능 담당에게 맡긴다. 화면의 '이 일이 일어나게 하기'와 같은 길이다.
같은 id 는 자동 실행기가 중복으로 거르므로, 같은 일을 두 번 넘겨도 한 번만 처리된다.

예: 기능 2(동네 일정)가 사장님 승인을 받은 일정 → 기능 1(발주 늘리기·줄이기), 기능 3(그날 인원 점검).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from restaurant_agent.core.calendar import now_kst
from restaurant_agent.core.config import Settings


def send(
    event_type: str,
    payload: dict[str, Any],
    *,
    event_id: str,
    title: str,
    label: str,
    occurred_at: datetime | None = None,
) -> dict[str, Any]:
    """받은편지함에 이벤트를 넣고, 넣은 내용을 돌려준다 (기록·화면 표시용)."""
    settings = Settings.load()
    line = {
        "id": event_id,
        "type": event_type,
        "occurred_at": (occurred_at or now_kst()).isoformat(),
        "title": title,
        "label": label,
        "payload": payload,
    }
    settings.runs_dir.mkdir(parents=True, exist_ok=True)
    with (settings.runs_dir / "inbox.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return {"to": event_type.split(".", 1)[0], "id": event_id, "type": event_type, "title": title}
