"""사장님 화면(web/)이 쓰는 API. 실행: uv run restaurant-agent serve  (기본 127.0.0.1:8000)

파일 기반 공용 데이터(프로필, 캘린더, 알림, 실행 기록)를 읽고 쓰며,
이벤트 실행은 백그라운드 스레드에서 돌리고 승인 요청이 오면 화면의 승인/거절을 기다린다.
"""

from __future__ import annotations

import json
import os
import threading
import traceback
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.calendar import CalendarEvent, CalendarStore
from restaurant_agent.core.checkpoint import FileSaver
from restaurant_agent.core.config import PROJECT_ROOT, Settings
from restaurant_agent.core.events import Event, load_events
from restaurant_agent.core.feature import discover_features
from restaurant_agent.core.profile import (
    OwnerProfile,
    add_owner_note,
    clear_local_location,
    load_owner_notes,
    remove_owner_note,
    save_local_location,
)
from restaurant_agent.core.runlog import RunRecord, write_record
from restaurant_agent.core.runner import APPROVE, EventRun, reject
from restaurant_agent.core.schedule import plan
from restaurant_agent.features.event_scout.owner_text import outlook
from restaurant_agent.features.event_scout.sales_link import SalesHistory
from restaurant_agent.web.autopilot import Autopilot, Item, load_timeline
from restaurant_agent.web.briefing import build_briefing, describe_request


@asynccontextmanager
async def lifespan(_: FastAPI):
    _restore_live()  # 서버를 끄기 전에 승인 대기였던 실행을 다시 띄운다
    # 서버가 켜져 있는 동안 자동 실행기가 백그라운드에서 돈다 (AUTOPILOT=off 면 끔)
    if os.getenv("AUTOPILOT", "on").lower() not in ("off", "0", "false"):
        _autopilot().start()
    yield
    if _AUTO:
        _autopilot().stop()


app = FastAPI(title="restaurant-agent", version="0.1.0", lifespan=lifespan)


def _settings() -> Settings:
    return Settings.load()


def _profile() -> OwnerProfile:
    return OwnerProfile.load(_settings().profile_path)


def _calendar() -> CalendarStore:
    return CalendarStore(_settings().calendar_path)


def _for_owner(events: list[CalendarEvent]) -> list[dict[str, Any]]:
    """화면용 일정: 사장님이 읽을 한두 문장(outlook)을 붙이고, 저장용 근거·점수는 뺀다."""
    if not events:
        return []
    sales = SalesHistory.load(fallback=_profile().preferences.get("sales_data_path"))
    hidden = ("reasons", "prep_notes", "relevance_score", "confidence")
    return [
        {k: v for k, v in e.summary().items() if k not in hidden} | {"outlook": outlook(e, sales)}
        for e in events
    ]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


# ---- 매장 ----------------------------------------------------------------------


@app.get("/api/store")
def get_store() -> dict[str, Any]:
    p = _profile()
    return {
        "owner_name": p.owner_name,
        "restaurant_name": p.restaurant_name,
        "cuisine": p.cuisine,
        "goal": p.goal,
        "signature_menu": p.signature_menu,
        "preferences": p.preferences,
        "location": p.location().to_dict(),
        "location_source": p.location_source,
    }


class LocationIn(BaseModel):
    address: str = Field(min_length=2, description='"시 구 동" (예: 서울 송파구 잠실동)')
    venues: list[str] = Field(default_factory=list)


@app.put("/api/store/location")
def set_location(body: LocationIn) -> dict[str, Any]:
    """공용 프로필 파일은 그대로 두고 로컬 위치 파일(data/private/)에 저장한다."""
    save_local_location(body.address.strip(), [v.strip() for v in body.venues if v.strip()])
    _AGENT_CACHE.clear()  # 프롬프트에 위치가 들어가므로 다시 만든다
    p = _profile()
    return {"location": p.location().to_dict(), "location_source": p.location_source}


@app.delete("/api/store/location")
def reset_location() -> dict[str, Any]:
    """로컬 위치를 지우고 프로필의 위치로 되돌린다."""
    clear_local_location()
    _AGENT_CACHE.clear()
    p = _profile()
    return {"location": p.location().to_dict(), "location_source": p.location_source}


# ---- 캘린더 ---------------------------------------------------------------------


@app.get("/api/calendar")
def get_calendar(days: int = 14, start: date | None = None) -> dict[str, Any]:
    start = start or date.today()
    events = _calendar().query(start, start + timedelta(days=days), include_cancelled=True)
    return {"start": start, "days": days, "events": _for_owner(events)}


@app.get("/api/calendar/adjustment")
def get_adjustment(days: int = 7, start: date | None = None) -> dict[str, Any]:
    start = start or date.today()
    store = _calendar()
    return {
        "days": [
            {
                "date": (d := start + timedelta(days=i)).isoformat(),
                **store.daily_channel_adjustment(d),
            }
            for i in range(days)
        ]
    }


# ---- 알림·실행 기록 -----------------------------------------------------------------


@app.get("/api/alerts")
def get_alerts(limit: int = 50) -> dict[str, Any]:
    """보낸 알림 (최근 순). 화면의 상세 보기를 위해 알림이 다룬 캘린더 일정을 붙인다."""
    alerts = list(reversed(_read_jsonl(_settings().runs_dir / "alerts.jsonl")))[:limit]
    store = _calendar()
    for a in alerts:
        found = (store.get(i) for i in a.get("event_ids") or [])
        a["events"] = _for_owner([e for e in found if e])
    return {"alerts": alerts}


@app.get("/api/runs")
def get_runs(limit: int = 50) -> dict[str, Any]:
    runs_dir = _settings().runs_dir
    records: list[dict[str, Any]] = []
    for path in sorted(runs_dir.glob("[0-9]*.jsonl")):
        records += _read_jsonl(path)
    records.sort(key=lambda r: r.get("recorded_at", ""), reverse=True)
    return {"runs": records[:limit]}


# ---- 기능·예제 이벤트 ---------------------------------------------------------------


@app.get("/api/features")
def get_features() -> dict[str, Any]:
    out = []
    for f in discover_features():
        examples_path = PROJECT_ROOT / "data" / "examples" / f.name / "events.jsonl"
        examples = load_events(examples_path) if examples_path.exists() else []
        out.append(
            {
                "name": f.name,
                "description": f.description,
                "tools": [getattr(t, "name", getattr(t, "__name__", str(t))) for t in f.tools],
                "approval_required": list(f.approval_required),
                "example_events": [e.model_dump(mode="json") for e in examples],
            }
        )
    return {"features": out}


@app.get("/api/scenarios")
def get_scenarios() -> dict[str, Any]:
    """데모 시나리오: 사장님이 읽을 상황 설명 + 실행할 이벤트 (data/examples/demo_scenarios.json)."""
    path = PROJECT_ROOT / "data" / "examples" / "demo_scenarios.json"
    if not path.exists():
        return {"scenarios": []}
    scenarios = json.loads(path.read_text(encoding="utf-8"))["scenarios"]
    return {"scenarios": [{"ready": True, "tags": [], **s} for s in scenarios]}


# ---- 이벤트 실행 (승인 대기 포함) ------------------------------------------------------

_AGENT_CACHE: dict[str, Any] = {}
_LIVE: dict[str, LiveRun] = {}
_LIVE_LOCK = threading.Lock()


_SAVERS: dict[Path, FileSaver] = {}
_PENDING_LOCK = threading.Lock()


def _saver() -> FileSaver:
    """대화 상태를 runs/checkpoints.pkl 에 남겨, 서버를 다시 켜도 승인 대기를 이어 간다."""
    path = _settings().runs_dir / "checkpoints.pkl"
    if path not in _SAVERS:
        _SAVERS[path] = FileSaver(path)
    return _SAVERS[path]


def _agent():
    if "agent" not in _AGENT_CACHE:
        s = _settings()
        _AGENT_CACHE["agent"] = build_agent(_profile(), model=s.model, checkpointer=_saver())
    return _AGENT_CACHE["agent"]


def _pending_path() -> Path:
    return _settings().runs_dir / "pending_runs.json"


def _restore_live() -> int:
    """pending_runs.json 의 승인 대기 실행을 화면에 다시 올린다. 에이전트는 결정할 때 되살린다."""
    path = _pending_path()
    if not path.exists():
        return 0
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return 0
    with _LIVE_LOCK:
        for item in saved.values():
            if item["id"] in _LIVE:
                continue
            live = LiveRun(Event.model_validate(item["run"]["event"]), item.get("title", ""))
            live.id, live.started_at = item["id"], item["started_at"]
            live.status, live.pending, live._saved = (
                "waiting_approval",
                item["pending"],
                item["run"],
            )
            _LIVE[live.id] = live
    return len(saved)


Status = Literal["running", "waiting_approval", "done", "error"]


class LiveRun:
    def __init__(self, event: Event, title: str = "") -> None:
        self.id = uuid.uuid4().hex[:12]
        self.event = event
        self.title = title
        self.status: Status = "running"
        self.started_at = datetime.now().isoformat()
        self.pending: list[dict[str, Any]] = []
        self.record: RunRecord | None = None
        self.error = ""
        self._run: EventRun | None = None
        self._saved: dict[str, Any] | None = None  # 서버 재시작 뒤 되살릴 실행 (snapshot)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "event": self.event.model_dump(mode="json"),
            "title": self.title,
            "status": self.status,
            "started_at": self.started_at,
            "pending": self.pending,
            "record": asdict(self.record) if self.record else None,
            "error": self.error,
        }

    def _work(self, step) -> None:
        try:
            pending = step()
            if pending:
                self.pending, self.status = pending, "waiting_approval"
                return
            self.record = self._run.record()
            self.record.title = self.title
            write_record(_settings().runs_dir, self.record)
            self.status = "done"
        except Exception as exc:  # 화면에 그대로 보여 준다
            self.error = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
            self.status = "error"
        finally:
            self._persist()

    def _persist(self) -> None:
        """승인 대기면 pending_runs.json 에 남기고, 끝났으면 지우고 대화 상태도 정리한다."""
        with _PENDING_LOCK:
            path = _pending_path()
            try:
                saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            except ValueError:
                saved = {}
            if self.status == "waiting_approval" and self._run is not None:
                saved[self.id] = {
                    "id": self.id,
                    "title": self.title,
                    "started_at": self.started_at,
                    "pending": self.pending,
                    "run": self._run.snapshot(),
                }
            elif self.status in ("done", "error"):
                saved.pop(self.id, None)
                if self._run is not None:
                    _saver().delete_thread(self._run.thread_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(saved, ensure_ascii=False, default=str), encoding="utf-8")

    def start(self) -> None:
        def step():
            self._run = EventRun(_agent(), self.event, store_name=_profile().restaurant_name)
            return self._run.start()

        threading.Thread(target=self._work, args=(step,), daemon=True).start()

    def decide(self, decisions: list[dict[str, Any]]) -> None:
        asked = self.pending
        self.status, self.pending = "running", []

        def step():
            if self._run is None and self._saved is not None:  # 서버 재시작 뒤 첫 결정
                self._run = EventRun.restore(_agent(), self._saved)
                self._saved = None
                if not self._run.pending:  # 그사이 처리된 후속 조치 → 그대로 마무리
                    return None
                if _brief(self._run.pending) != _brief(asked):  # 바뀌었으면 다시 묻는다
                    return self._run.pending
            return self._run.resume(decisions)

        threading.Thread(target=self._work, args=(step,), daemon=True).start()


def _brief(requests: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (r["name"], json.dumps(r.get("args", {}), sort_keys=True, default=str)) for r in requests
    ]


class RunIn(BaseModel):
    type: str = Field(description="이벤트 type (예: event_scout.daily_scan)")
    payload: dict[str, Any] = Field(default_factory=dict)
    id: str | None = None
    title: str = Field(default="", description="화면에 보일 이름 (예: 데모 시나리오 제목)")
    occurred_at: datetime | None = Field(
        default=None, description="이벤트 시각. 데모처럼 데이터 기준일에 맞출 때만 (없으면 지금)"
    )


@app.post("/api/live-runs")
def start_run(body: RunIn) -> dict[str, Any]:
    event = Event(
        id=body.id or f"ui-{uuid.uuid4().hex[:8]}",
        type=body.type,
        occurred_at=body.occurred_at or datetime.now(),
        payload=body.payload,
        source="ui",
    )
    live = LiveRun(event, body.title)
    with _LIVE_LOCK:
        _LIVE[live.id] = live
    live.start()
    return live.to_dict()


@app.get("/api/live-runs")
def list_live_runs() -> dict[str, Any]:
    with _LIVE_LOCK:
        runs = sorted(_LIVE.values(), key=lambda r: r.started_at, reverse=True)
    return {"runs": [r.to_dict() for r in runs]}


@app.get("/api/briefing")
def get_briefing() -> dict[str, Any]:
    """사장님 아침 브리핑: 결정할 일·보낼 문자·미리 알아 둘 일정을 한 장으로 (web/briefing.py)."""
    p = _profile()
    with _LIVE_LOCK:
        waiting = [r.to_dict() for r in _LIVE.values() if r.status == "waiting_approval"]
    waiting.sort(key=lambda r: r["started_at"])
    now = datetime.now()  # 실행 기록·캘린더 화면과 같은 기준 (매장 PC 시각)
    events = _calendar().query(now.date(), now.date() + timedelta(days=4))
    return build_briefing(
        owner_name=p.owner_name,
        store_name=p.restaurant_name,
        now=now,
        waiting_runs=waiting,
        records=get_runs(limit=30)["runs"],
        events=[e.summary() for e in events],
        draft_lookup=_shift_draft,
    ) | {"remembered": list(reversed(load_owner_notes()))[:5]}


def _shift_draft(draft_id: str) -> dict[str, Any] | None:
    """근무표 초안 읽기 (기능 3 파일, 읽기만). 기능이 없거나 못 읽으면 None."""
    try:
        from restaurant_agent.features.shift_scheduler.data import load_draft
    except ImportError:
        return None
    return load_draft(draft_id)


@app.get("/api/schedule")
def get_schedule(week: str | None = None, draft: str | None = None) -> dict[str, Any]:
    """근무표 화면: 직원 × 요일 표, 인원 부족, 긴급 결근, 대기 요청 (기능 3 파일, 읽기만)."""
    try:
        from restaurant_agent.features.shift_scheduler import view
    except ImportError as exc:
        raise HTTPException(404, "근무표 기능이 없음") from exc
    week = week or view.default_week()
    if not week:
        return {"week_start": None, "source": "none", "weeks": []}
    try:
        return view.week_view(week, draft)
    except KeyError as exc:
        raise HTTPException(404, f"없는 초안: {draft}") from exc
    except ValueError as exc:
        raise HTTPException(422, f"주 시작일 형식이 아님: {week}") from exc


@app.get("/api/live-runs/{run_id}")
def get_live_run(run_id: str) -> dict[str, Any]:
    return _live(run_id).to_dict()


class DecisionIn(BaseModel):
    approve: list[bool] = Field(description="승인 요청 순서대로 승인(true)/거절(false)")
    message: str = "사장님이 승인을 거절했습니다."
    note: str = Field(
        "",
        description="사장님이 직접 한 말 (예: '계란은 연말까지 20판이 맞아'). 다음 판단에도 쓴다",
    )


@app.post("/api/live-runs/{run_id}/decision")
def decide(run_id: str, body: DecisionIn) -> dict[str, Any]:
    live = _live(run_id)
    if live.status != "waiting_approval":
        raise HTTPException(409, f"승인 대기 상태가 아님: {live.status}")
    if len(body.approve) != len(live.pending):
        raise HTTPException(422, f"승인 요청 {len(live.pending)}개에 결정 {len(body.approve)}개")
    note = body.note.strip()
    message = f"{body.message} 사장님 말: {note}" if note else body.message
    if note:  # 다음 실행부터 모든 기능의 프롬프트(프로필)에 들어간다
        add_owner_note(note, about=describe_request(live.pending[0], _shift_draft)["sentence"][:40])
        _AGENT_CACHE.clear()
    live.decide([APPROVE if ok else reject(message) for ok in body.approve])
    return live.to_dict()


@app.get("/api/owner-notes")
def get_owner_notes() -> dict[str, Any]:
    """비서가 기억하는 사장님 말 (최근 순)."""
    return {"notes": list(reversed(load_owner_notes()))}


@app.delete("/api/owner-notes/{note_id}")
def delete_owner_note(note_id: str) -> dict[str, Any]:
    if not remove_owner_note(note_id):
        raise HTTPException(404, "없는 메모")
    _AGENT_CACHE.clear()
    return get_owner_notes()


def _live(run_id: str) -> LiveRun:
    with _LIVE_LOCK:
        live = _LIVE.get(run_id)
    if not live:
        raise HTTPException(404, "실행을 찾을 수 없음")
    return live


# ---- 자동 실행 (백그라운드) ------------------------------------------------------------

_AUTO: dict[str, Autopilot] = {}
DEMO_TIMELINE = PROJECT_ROOT / "data" / "examples" / "demo_timeline.jsonl"
DEMO_START = datetime.fromisoformat("2026-12-16T06:00:00+09:00")
DEMO_END = datetime.fromisoformat("2026-12-17T23:00:00+09:00")


def _launch(event: Event, title: str) -> str:
    live = LiveRun(event, title)
    with _LIVE_LOCK:
        _LIVE[live.id] = live
    live.start()
    return live.id


def _run_status(run_id: str) -> str:
    with _LIVE_LOCK:
        live = _LIVE.get(run_id)
    return live.status if live else "done"


def _record_duplicate(event: Event, title: str) -> None:
    write_record(
        _settings().runs_dir,
        RunRecord(
            event.id,
            event.type,
            "-",
            "duplicate",
            "같은 일이 다시 들어와 처리하지 않았습니다 (이벤트 id 중복).",
            title=title,
            occurred_at=event.occurred_at.isoformat(),
        ),
    )


def _autopilot() -> Autopilot:
    if "auto" not in _AUTO:
        runs = _settings().runs_dir
        _AUTO["auto"] = Autopilot(
            launch=_launch,
            status=_run_status,
            record_duplicate=_record_duplicate,
            profile=_profile,
            state_path=runs / "autopilot.json",
            inbox_path=runs / "inbox.jsonl",
        )
    return _AUTO["auto"]


@app.get("/api/autopilot")
def get_autopilot() -> dict[str, Any]:
    """자동 실행 상태: 켜짐 여부, 지금(데모면 가상) 시각, 다음 할 일, 최근 활동(실행 상태 포함)."""
    snap = _autopilot().snapshot()
    for a in snap["activity"]:
        run_id = a.get("run_id")
        with _LIVE_LOCK:
            live = _LIVE.get(run_id) if run_id else None
        if live:
            a["status"] = live.status
            if live.record:
                a["outcome"] = live.record.outcome
    return snap


class AutopilotIn(BaseModel):
    enabled: bool


@app.post("/api/autopilot")
def set_autopilot(body: AutopilotIn) -> dict[str, Any]:
    auto = _autopilot()
    auto.set_enabled(body.enabled)
    if body.enabled:
        auto.start()
    return get_autopilot()


@app.post("/api/autopilot/demo")
def start_demo() -> dict[str, Any]:
    """빨리감기 데모: 282브런치 12/16~12/17 의 정기 일정과 바깥 일을 가상 시계로 흘려보낸다."""
    items = load_timeline(DEMO_TIMELINE) + [
        Item(p.at, p.event, p.title, p.source) for p in plan(_profile(), DEMO_START, DEMO_END)
    ]
    auto = _autopilot()
    auto.start_demo(items, DEMO_START, DEMO_END)
    auto.start()
    return get_autopilot()


@app.delete("/api/autopilot/demo")
def stop_demo() -> dict[str, Any]:
    _autopilot().stop_demo()
    return get_autopilot()


class InboxIn(BaseModel):
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    id: str | None = None
    title: str = ""
    label: str = Field(default="", description="어디서 온 일인지 (손님 제보, 직원 앱 …)")
    occurred_at: datetime | None = None


@app.post("/api/inbox")
def post_inbox(body: InboxIn) -> dict[str, Any]:
    """바깥에서 생긴 일을 받은편지함에 넣는다. 자동 실행기가 알아서 집어 처리한다."""
    raw = body.model_dump(mode="json", exclude_none=True)
    raw.setdefault("id", f"inbox-{uuid.uuid4().hex[:8]}")
    auto = _autopilot()
    auto.submit(raw)
    return {"queued": raw["id"], "enabled": auto.enabled, "running": auto.running}
