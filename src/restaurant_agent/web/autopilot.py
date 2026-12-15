"""자동 실행기: API 서버가 켜져 있는 동안 백그라운드에서 이벤트를 받아 에이전트를 돌린다.

사장님이 시키지 않아도 일이 시작되는 두 길:
  - 정기 일정 (core.schedule): 아침 일정 점검, 마감 후 발주, 주간 근무표
  - 받은편지함 (runs/inbox.jsonl): 바깥에서 생긴 일 (손님 제보, 직원 요청, 발주 입력 …)
    한 줄에 이벤트 하나 {"id", "type", "payload", "title"?, "label"?, "occurred_at"?}.
    POS·직원 앱 연동 대신 이 파일에 줄을 붙이면 된다 (화면의 데모 카드도 여기로 넣는다).

한 번에 한 건씩 시각 순으로 처리한다. 승인을 기다리는 건은 막지 않고 다음 일로 넘어간다 (승인은 화면에서).
같은 이벤트 id 가 다시 오면 에이전트를 부르지 않고 '중복'으로만 기록한다.

빨리감기 데모: 가상 시계로 정해진 기간(예: 282브런치 12/16~12/17)을 흘려보낸다.
정기 일정과 타임라인의 바깥 일을 시각 순으로, 앞의 일이 끝나는 대로 다음 시각으로 건너뛴다.
"""

from __future__ import annotations

import json
import threading
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from restaurant_agent.core.calendar import KST, now_kst
from restaurant_agent.core.events import Event
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.core.schedule import plan

SOURCE_LABEL = {"schedule": "정기 일정", "inbox": "들어온 일"}
CATCH_UP = timedelta(hours=3)  # 서버가 꺼져 있던 동안 놓친 정기 일은 최근 3시간 것만 한다


@dataclass(order=True)
class Item:
    at: datetime
    event: Event = field(compare=False)
    title: str = field(compare=False, default="")
    source: str = field(compare=False, default="inbox")
    label: str = field(compare=False, default="")  # 손님 제보, 직원 앱 … (없으면 source 이름)


def _parse_line(line: str, now: datetime) -> Item | None:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or "type" not in raw:
        return None
    occurred = raw.get("occurred_at")
    event = Event(
        id=str(raw.get("id") or f"inbox-{now:%Y%m%d%H%M%S%f}"),
        type=str(raw["type"]),
        occurred_at=datetime.fromisoformat(occurred) if occurred else now,
        payload=raw.get("payload") or {},
        source="inbox",
    )
    return Item(now, event, str(raw.get("title") or ""), "inbox", str(raw.get("label") or ""))


class Autopilot:
    def __init__(
        self,
        *,
        launch: Callable[[Event, str], str],
        status: Callable[[str], str],
        record_duplicate: Callable[[Event, str], None],
        profile: Callable[[], OwnerProfile],
        state_path: Path,
        inbox_path: Path,
        tick: float = 2.0,
        demo_pause: float = 2.0,
    ) -> None:
        self._launch, self._status, self._dup, self._profile = (
            launch,
            status,
            record_duplicate,
            profile,
        )
        self.state_path, self.inbox_path = state_path, inbox_path
        self.tick, self.demo_pause = tick, demo_pause
        self.lock = threading.RLock()
        self.mode: Literal["live", "demo"] = "live"
        self.clock: datetime | None = None  # 데모 가상 시각
        self.demo_end: datetime | None = None
        self.demo_done = False
        self.pending: list[Item] = []
        self.activity: list[dict[str, Any]] = []
        self.current: str | None = None
        self._demo_seen: set[str] = set()
        self._next_jump = 0.0
        state = self._load_state()
        self.enabled: bool = state.get("enabled", True)
        self._seen: set[str] = set(state.get("seen", []))
        self._inbox_lines: int = state.get("inbox_lines", self._count_inbox())
        last = state.get("last_check")
        self._last_check = max(
            datetime.fromisoformat(last) if last else now_kst(), now_kst() - CATCH_UP
        )
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- 상태 저장 ----------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(
                {
                    "enabled": self.enabled,
                    "seen": sorted(self._seen)[-2000:],
                    "inbox_lines": self._inbox_lines,
                    "last_check": self._last_check.isoformat(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def _count_inbox(self) -> int:
        if not self.inbox_path.exists():
            return 0
        return len(self.inbox_path.read_text(encoding="utf-8").splitlines())

    # ---- 바깥에서 부르는 것 ------------------------------------------------------------

    def now(self) -> datetime:
        return self.clock if self.mode == "demo" and self.clock else now_kst()

    def submit(self, raw: dict[str, Any]) -> None:
        """받은편지함에 일 하나를 넣는다 (화면의 '이 일이 일어나게 하기', 외부 연동)."""
        self.inbox_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock, self.inbox_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(raw, ensure_ascii=False) + "\n")

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            self.enabled = enabled
            if enabled and self.mode == "live":
                self._last_check = max(self._last_check, now_kst() - CATCH_UP)
            self._save_state()

    def start_demo(self, items: list[Item], start: datetime, end: datetime) -> None:
        with self.lock:
            self.mode, self.clock, self.demo_end, self.demo_done = "demo", start, end, False
            self.pending = sorted(items)
            self._demo_seen = set()
            self.enabled = True
            self._next_jump = 0.0

    def stop_demo(self) -> None:
        with self.lock:
            self.mode, self.clock, self.demo_end, self.demo_done = "live", None, None, False
            self.pending = [i for i in self.pending if i.source == "inbox"]
            self._last_check = now_kst()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def snapshot(self, upcoming_days: int = 2) -> dict[str, Any]:
        with self.lock:
            now = self.now()
            if self.mode == "demo":
                upcoming = self.pending[:6]
            else:
                planned = plan(self._profile(), now, now + timedelta(days=upcoming_days))
                upcoming = sorted(
                    self.pending + [Item(p.at, p.event, p.title, p.source) for p in planned]
                )[:6]
            return {
                "enabled": self.enabled,
                "running": self.running,
                "mode": self.mode,
                "now": now.isoformat(),
                "demo_end": self.demo_end.isoformat() if self.demo_end else None,
                "demo_done": self.demo_done,
                "busy": self._busy(),
                "upcoming": [self._item_dict(i) for i in upcoming],
                "activity": list(reversed(self.activity))[:30],
            }

    # ---- 한 바퀴 ----------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:  # 한 번 실패해도 자동 실행은 계속
                import traceback

                traceback.print_exc()
            self._stop.wait(self.tick)

    def _busy(self) -> bool:
        return self.current is not None and self._status(self.current) == "running"

    def step(self) -> None:
        """한 번 둘러보기: 새로 생긴 일을 모으고, 손이 비면 다음 일을 시작한다."""
        with self.lock:
            if not self.enabled:
                return
            now = self.now()
            if self.mode == "live":
                for p in plan(self._profile(), self._last_check, now):
                    self.pending.append(Item(p.at, p.event, p.title, p.source))
                self._last_check = now
            self._read_inbox(now)
            self.pending.sort()
            if self._busy():
                return
            if self.pending and self.pending[0].at <= now:
                self._process(self.pending.pop(0))
            elif self.mode == "demo":
                if _time.monotonic() < self._next_jump:
                    return  # 화면에서 진행이 보이도록 잠깐 쉬었다가 다음 시각으로
                if self.pending:
                    self.clock = self.pending[0].at
                elif not self.demo_done:
                    self.demo_done = True
                    if self.demo_end:
                        self.clock = self.demo_end
            if self.mode == "live":
                self._save_state()

    def _read_inbox(self, now: datetime) -> None:
        if not self.inbox_path.exists():
            return
        lines = self.inbox_path.read_text(encoding="utf-8").splitlines()
        for line in lines[self._inbox_lines :]:
            if line.strip() and not line.lstrip().startswith("#"):
                item = _parse_line(line, now)
                if item:
                    self.pending.append(item)
        self._inbox_lines = len(lines)

    def _process(self, item: Item) -> None:
        seen = self._demo_seen if self.mode == "demo" else self._seen
        entry = self._item_dict(item)
        if item.event.id in seen:
            self._dup(item.event, item.title)
            entry.update(outcome="duplicate", run_id=None)
        else:
            seen.add(item.event.id)
            self.current = self._launch(item.event, item.title)
            entry.update(run_id=self.current)
        self.activity.append(entry)
        del self.activity[:-100]
        self._next_jump = _time.monotonic() + self.demo_pause

    @staticmethod
    def _item_dict(i: Item) -> dict[str, Any]:
        return {
            "at": i.at.astimezone(KST).isoformat(),
            "title": i.title,
            "source": i.source,
            "label": i.label or SOURCE_LABEL.get(i.source, i.source),
            "event_id": i.event.id,
            "event_type": i.event.type,
        }


def load_timeline(path: Path) -> list[Item]:
    """데모 타임라인: 한 줄에 {"at", "title", "label", "event": {id, type, payload}}."""
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        raw = json.loads(line)
        at = datetime.fromisoformat(raw["at"])
        ev = raw["event"]
        items.append(
            Item(
                at,
                Event(
                    id=ev["id"],
                    type=ev["type"],
                    occurred_at=at,
                    payload=ev.get("payload") or {},
                    source="inbox",
                ),
                raw.get("title", ""),
                "inbox",
                raw.get("label", ""),
            )
        )
    return items
