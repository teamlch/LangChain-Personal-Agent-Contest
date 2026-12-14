"""공용 캘린더: 기능들이 함께 쓰는 '매출에 영향을 줄 일정' 저장소.

- 기능 2(event_scout)가 찾은 외부 이벤트를 기록한다.
- 기능 1(발주)·기능 3(근무표)은 get_calendar_events 도구로 읽어서
  예상 수요 증감(demand_impact_pct)을 발주량·필요 인원에 반영한다.
- 같은 이벤트를 다시 저장하면 바뀐 필드만 history 에 남는다 (일정 변경·취소 = 변동 내역).

저장 형식은 JSON 파일 하나 (data/calendar/events.json). ICS 로 내보내 휴대폰 캘린더에서도 볼 수 있다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

try:  # 프로세스 간 잠금 (macOS·Linux). Windows 에서는 스레드 잠금만 쓴다.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

from pydantic import BaseModel, Field

KST = ZoneInfo("Asia/Seoul")

Category = Literal[
    "sports",
    "concert",
    "game",
    "performance",
    "festival",
    "holiday",
    "weather",
    "hype",
    "local_change",
    "other",
]
Status = Literal["scheduled", "tentative", "changed", "cancelled"]

# 변동으로 기록할 필드
TRACKED_FIELDS = (
    "title",
    "start",
    "end",
    "location",
    "status",
    "demand_impact_pct",
    "delivery_impact_pct",
    "dine_in_impact_pct",
)
# 수요 영향은 이 정도(%p) 이상 바뀌어야 변동으로 본다
IMPACT_CHANGE_THRESHOLD = 5.0


def now_kst() -> datetime:
    return datetime.now(KST)


def _normalize(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def make_event_id(category: str, key: str) -> str:
    """같은 이벤트면 날짜가 바뀌어도 같은 id 가 되도록 (카테고리 + 정규화한 이름) 으로 만든다."""
    digest = hashlib.sha1(f"{category}:{_normalize(key)}".encode()).hexdigest()
    return f"{category}-{digest[:10]}"


class ChangeRecord(BaseModel):
    at: datetime
    field: str
    old: Any = None
    new: Any = None


class CalendarEvent(BaseModel):
    id: str = ""
    title: str
    category: Category = "other"
    start: datetime
    end: datetime | None = None
    all_day: bool = False
    location: str = ""
    kind: str = Field(
        "", description="세부 종류 (national_team_match, kpop_concert, game_festival ...)"
    )
    demand_impact_pct: float = Field(
        0.0, description="예상 매출 증감(%) 합계 = 배달·내방을 매장 매출 비중으로 가중한 값"
    )
    delivery_impact_pct: float = Field(0.0, description="배달 주문 증감(%)")
    dine_in_impact_pct: float = Field(0.0, description="내방(홀·포장) 손님 증감(%)")
    peak_hours: str = Field("", description="영향이 큰 시간대 (예: 19:00-23:00)")
    confidence: float = Field(0.5, ge=0, le=1)
    relevance_score: float = Field(0.0, ge=0, le=1)
    reasons: list[str] = Field(default_factory=list, description="연관성 판단 근거")
    prep_notes: list[str] = Field(default_factory=list, description="준비 사항")
    sources: list[str] = Field(default_factory=list, description="근거 URL")
    status: Status = "scheduled"
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    notified_at: datetime | None = None
    history: list[ChangeRecord] = Field(default_factory=list)

    def model_post_init(self, _: Any) -> None:
        if self.start.tzinfo is None:
            self.start = self.start.replace(tzinfo=KST)
        if self.end is not None and self.end.tzinfo is None:
            self.end = self.end.replace(tzinfo=KST)
        if not self.id:
            self.id = make_event_id(self.category, self.title)

    @property
    def effective_end(self) -> datetime:
        if self.end:
            return self.end
        return self.start + (timedelta(days=1) if self.all_day else timedelta(hours=2))

    def summary(self) -> dict[str, Any]:
        """다른 기능이 읽기 좋은 요약 (history 제외)."""
        return self.model_dump(mode="json", exclude={"history"})


class UpsertResult(BaseModel):
    action: Literal["created", "updated", "unchanged"]
    event: CalendarEvent
    changes: list[ChangeRecord] = Field(default_factory=list)


def _changed(field: str, old: Any, new: Any) -> bool:
    if field == "demand_impact_pct":
        return abs((old or 0) - (new or 0)) >= IMPACT_CHANGE_THRESHOLD
    if field in ("delivery_impact_pct", "dine_in_impact_pct"):
        return abs((old or 0) - (new or 0)) >= IMPACT_CHANGE_THRESHOLD
    return old != new


_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.RLock())


class CalendarStore:
    """쓰기는 '읽기→수정→저장' 전체를 잠근다.
    에이전트가 도구를 병렬로 부르면 여러 스레드가 동시에 저장하므로 (실제 실행에서 발생),
    잠그지 않으면 임시 파일이 충돌하거나 서로의 일정을 덮어쓴다."""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _thread_lock(self.path):
            if fcntl is None:
                yield
                return
            with open(self.path.with_suffix(".lock"), "a") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file, fcntl.LOCK_UN)

    # ---- 저장소 ----
    def _load(self) -> dict[str, CalendarEvent]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text(encoding="utf-8") or "[]")
        return {e["id"]: CalendarEvent.model_validate(e) for e in raw}

    def _save(self, events: dict[str, CalendarEvent]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = [e.model_dump(mode="json") for e in sorted(events.values(), key=lambda e: e.start)]
        # 쓰기마다 다른 임시 파일 → 원자적으로 교체
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.stem, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ---- 쓰기 ----
    def upsert(self, event: CalendarEvent, at: datetime | None = None) -> UpsertResult:
        with self._locked():
            return self._upsert(event, at or now_kst())

    def _upsert(self, event: CalendarEvent, at: datetime) -> UpsertResult:
        events = self._load()
        existing = events.get(event.id)
        if existing is None:
            event.created_at = event.updated_at = at
            events[event.id] = event
            self._save(events)
            return UpsertResult(action="created", event=event)

        changes = [
            ChangeRecord(
                at=at,
                field=f,
                old=_jsonable(getattr(existing, f)),
                new=_jsonable(getattr(event, f)),
            )
            for f in TRACKED_FIELDS
            if _changed(f, getattr(existing, f), getattr(event, f))
        ]
        merged = event.model_copy(
            update={
                "created_at": existing.created_at,
                "notified_at": existing.notified_at,
                "history": existing.history + changes,
                "sources": _merge_unique(existing.sources, event.sources),
                "updated_at": at if changes else existing.updated_at,
            }
        )
        # 날짜·장소가 바뀌었고 호출자가 상태를 따로 주지 않았으면 'changed' 로 표시
        if merged.status == "scheduled" and any(
            c.field in ("start", "end", "location") for c in changes
        ):
            merged.status = "changed"
        events[event.id] = merged
        self._save(events)
        return UpsertResult(
            action="updated" if changes else "unchanged", event=merged, changes=changes
        )

    def mark_notified(self, event_ids: Iterable[str], at: datetime | None = None) -> None:
        at = at or now_kst()
        with self._locked():
            events = self._load()
            for eid in event_ids:
                if eid in events:
                    events[eid].notified_at = at
            self._save(events)

    # ---- 읽기 ----
    def get(self, event_id: str) -> CalendarEvent | None:
        return self._load().get(event_id)

    def query(
        self,
        start: date | datetime | None = None,
        end: date | datetime | None = None,
        categories: Iterable[str] | None = None,
        min_impact_pct: float | None = None,
        include_cancelled: bool = False,
    ) -> list[CalendarEvent]:
        lo = _as_dt(start) if start else None
        hi = _as_dt(end, end_of_day=True) if end else None
        cats = set(categories) if categories else None
        out = []
        for e in self._load().values():
            if (
                lo and e.effective_end <= lo
            ):  # 끝 시각은 포함하지 않음 (종일 일정 = 다음날 0시 전까지)
                continue
            if hi and e.start > hi:
                continue
            if cats and e.category not in cats:
                continue
            if min_impact_pct is not None and abs(e.demand_impact_pct) < min_impact_pct:
                continue
            if not include_cancelled and e.status == "cancelled":
                continue
            out.append(e)
        return sorted(out, key=lambda e: e.start)

    def changes_since(self, since: datetime) -> list[tuple[CalendarEvent, list[ChangeRecord]]]:
        out = []
        for e in self._load().values():
            recent = [c for c in e.history if c.at >= since]
            if recent:
                out.append((e, recent))
        return out

    def daily_demand_adjustment(self, day: date) -> float:
        """그날 겹치는 이벤트들의 수요 증감(%) 합. 발주·근무표에서 바로 쓰는 값."""
        return round(sum(e.demand_impact_pct for e in self.query(day, day)), 1)

    def daily_channel_adjustment(self, day: date) -> dict[str, float]:
        """그날의 증감(%)을 채널별로. 발주는 total, 홀 인원은 dine_in, 주방·배달 인원은 delivery."""
        events = self.query(day, day)
        return {
            "total": round(sum(e.demand_impact_pct for e in events), 1),
            "delivery": round(sum(e.delivery_impact_pct for e in events), 1),
            "dine_in": round(sum(e.dine_in_impact_pct for e in events), 1),
        }

    # ---- 내보내기 ----
    def export_ics(self, path: Path, events: Iterable[CalendarEvent] | None = None) -> Path:
        events = list(events) if events is not None else self.query(include_cancelled=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(to_ics(events), encoding="utf-8")
        return path


def _jsonable(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


def _merge_unique(a: list[str], b: list[str]) -> list[str]:
    return list(dict.fromkeys([*a, *b]))


def _as_dt(d: date | datetime, end_of_day: bool = False) -> datetime:
    if isinstance(d, datetime):
        return d if d.tzinfo else d.replace(tzinfo=KST)
    t = datetime.max.time() if end_of_day else datetime.min.time()
    return datetime.combine(d, t, tzinfo=KST)


# ---- ICS ----------------------------------------------------------------------


def _ics_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _ics_dt(dt: datetime) -> str:
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")


def to_ics(events: Iterable[CalendarEvent]) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//restaurant-agent//calendar//KO",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:매장 이벤트 캘린더",
    ]
    stamp = _ics_dt(now_kst())
    for e in events:
        desc = [
            f"예상 매출 {e.demand_impact_pct:+.0f}% "
            f"(배달 {e.delivery_impact_pct:+.0f}%, 내방 {e.dine_in_impact_pct:+.0f}%)"
        ]
        if e.peak_hours:
            desc.append(f"피크 {e.peak_hours}")
        desc += [f"- {n}" for n in e.prep_notes]
        desc += e.sources[:3]
        lines += ["BEGIN:VEVENT", f"UID:{e.id}@restaurant-agent", f"DTSTAMP:{stamp}"]
        if e.all_day:
            end = (e.end or e.start + timedelta(days=1)).date()
            lines += [
                f"DTSTART;VALUE=DATE:{e.start.date():%Y%m%d}",
                f"DTEND;VALUE=DATE:{end:%Y%m%d}",
            ]
        else:
            lines += [f"DTSTART:{_ics_dt(e.start)}", f"DTEND:{_ics_dt(e.effective_end)}"]
        lines += [
            f"SUMMARY:{_ics_escape(e.title)}",
            f"DESCRIPTION:{_ics_escape(chr(10).join(desc))}",
            f"CATEGORIES:{e.category.upper()}",
            f"STATUS:{'CANCELLED' if e.status == 'cancelled' else 'TENTATIVE' if e.status == 'tentative' else 'CONFIRMED'}",
            f"X-DEMAND-IMPACT-PCT:{e.demand_impact_pct}",
        ]
        if e.location:
            lines.append(f"LOCATION:{_ics_escape(e.location)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
