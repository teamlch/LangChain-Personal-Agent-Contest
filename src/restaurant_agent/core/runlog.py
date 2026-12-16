"""실행 기록.

대회 제출물: 핵심 실행 기록 5건 이상 (행동한 사례, 침묵·보류·승인 거절 사례).
LangSmith trace 와 별개로, 이벤트 1건당 1줄을 runs/<날짜>.jsonl 에 남긴다.
제출할 기록은 runs/submitted/ 로 옮겨 커밋한다.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

Outcome = Literal["acted", "no_action", "rejected", "duplicate", "error"]


@dataclass
class RunRecord:
    event_id: str
    event_type: str
    thread_id: str
    outcome: Outcome
    final_answer: str = ""
    headline: str = ""
    """알림 목록에 보이는 키워드 한 줄 (final_answer 첫 줄)."""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    recorded_at: str = field(default_factory=lambda: datetime.now().isoformat())
    # 화면용 이름 (데모 시나리오 제목 등). 없으면 화면이 이벤트 종류로 이름을 붙인다.
    title: str = ""
    # 사장님 승인 후 실행된 행동이 만든 결과물 (core/deliverable.py 형식). 복사해서 보낼 문장 포함.
    deliverables: list[dict[str, Any]] = field(default_factory=list)
    # 일이 실제로 일어난 시각 (이벤트 occurred_at). recorded_at 은 비서가 처리를 끝낸 시각.
    occurred_at: str = ""


def write_record(runs_dir: Path, record: RunRecord) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{datetime.now():%Y%m%d}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(record), ensure_ascii=False, default=str) + "\n")
    return path
