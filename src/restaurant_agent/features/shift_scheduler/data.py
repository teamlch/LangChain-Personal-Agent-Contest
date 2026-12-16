"""기능 3 데이터 읽기/쓰기.

데이터 폴더(기본 data/examples/shift_scheduler, 환경 변수 SHIFT_SCHEDULER_DATA_DIR 로 변경):
  staff.csv                  직원 명단
  requests.jsonl             직원 요청 (day_off / availability_change / swap)
  manager_constraints.json   사장님이 입력한 배치 규칙 + 근무조 + 기본 필요 인원
  demand_forecast.csv        (선택) 날짜별 예상 수요 증감(%)
  staff_preferences.csv      (선택) 직원 선호(오픈·마감·주말, 기피 포지션, 선호 연속근무일)와 최근 만족도
  fairness_history.csv       (선택) 최근 4주 주말·오픈·마감 근무 횟수 (공정성 배분용)
  schedules/<월요일>.json     이미 공지된 근무표

상태 폴더(기본 runs/shift_scheduler, 환경 변수 SHIFT_SCHEDULER_STATE_DIR):
  drafts/<draft_id>.json     초안
  published/<월요일>.json     에이전트가 공지한 근무표 (데이터 폴더보다 우선)
  request_status.json        공지로 반영된 요청의 상태 덮어쓰기
  urgent_absences.json       긴급 휴무 처리 기록 (같은 직원·날짜 중복 방지)

예제 데이터 파일은 읽기만 하고 고치지 않는다.
"""

from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "examples" / "shift_scheduler"
DEFAULT_STATE_DIR = PROJECT_ROOT / "runs" / "shift_scheduler"

WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def data_dir() -> Path:
    return Path(os.getenv("SHIFT_SCHEDULER_DATA_DIR") or DEFAULT_DATA_DIR)


def state_dir() -> Path:
    return Path(os.getenv("SHIFT_SCHEDULER_STATE_DIR") or DEFAULT_STATE_DIR)


# ---- 시간 유틸 -------------------------------------------------------------------


def to_min(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def to_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_date(value: str) -> date:
    return date.fromisoformat(value[:10])


def week_dates(week_start: str) -> list[date]:
    start = parse_date(week_start)
    if start.weekday() != 0:
        raise ValueError(
            f"week_start 는 월요일이어야 합니다: {week_start} ({WEEKDAYS[start.weekday()]})"
        )
    return [start + timedelta(days=i) for i in range(7)]


def weekday_name(d: date) -> str:
    return WEEKDAYS[d.weekday()]


def required_break_min(span_min: int) -> int:
    """근로기준법 제54조: 4시간 근로에 30분, 8시간 근로에 1시간 이상 (보수적으로 계산)."""
    if span_min >= 8 * 60 + 30:
        return 60
    if span_min >= 4 * 60:
        return 30
    return 0


# ---- 근무 가능 시간 ----------------------------------------------------------------

_SEGMENT = re.compile(
    r"^\s*(?P<days>[월화수목금토일,\-~·\s]+?)\s+(?P<start>\d{1,2}:\d{2})\s*-\s*(?P<end>\d{1,2}:\d{2})\s*$"
)


def _expand_days(text: str) -> list[int]:
    days: list[int] = []
    for part in re.split(r"[,·\s]+", text.strip()):
        if not part:
            continue
        if "-" in part or "~" in part:
            a, b = re.split(r"[-~]", part)
            i, j = WEEKDAYS.index(a), WEEKDAYS.index(b)
            days.extend(k % 7 for k in range(i, (j if j >= i else j + 7) + 1))
        else:
            days.append(WEEKDAYS.index(part))
    return sorted(set(d % 7 for d in days))


def parse_availability(text: str) -> dict[int, list[tuple[int, int]]]:
    """'월-금 17:00-24:00; 토 15:00-22:00' → {요일번호: [(시작분, 끝분), ...]}"""
    result: dict[int, list[tuple[int, int]]] = {}
    for segment in re.split(r"[;/]", text or ""):
        if not segment.strip():
            continue
        m = _SEGMENT.match(segment)
        if not m:
            raise ValueError(f"근무 가능 시간 형식 오류: {segment!r} (예: '월-금 17:00-24:00')")
        window = (to_min(m["start"]), to_min(m["end"]))
        for d in _expand_days(m["days"]):
            result.setdefault(d, []).append(window)
    return result


# ---- 모델 -----------------------------------------------------------------------


@dataclass
class Staff:
    staff_id: str
    name: str
    role: str
    skill_level: str
    employment: str
    max_weekly_hours: float
    usual_availability: str
    min_weekly_hours: float = 0.0
    hourly_wage: int = 0
    is_minor: bool = False
    secondary_roles: list[str] = field(default_factory=list)
    availability: dict[int, list[tuple[int, int]]] = field(default_factory=dict)

    @property
    def is_senior(self) -> bool:
        return self.skill_level == "senior"

    def public(self) -> dict[str, Any]:
        return {
            "staff_id": self.staff_id,
            "name": self.name,
            "role": self.role,
            "skill_level": self.skill_level,
            "employment": self.employment,
            "max_weekly_hours": self.max_weekly_hours,
            "min_weekly_hours": self.min_weekly_hours,
            "usual_availability": self.usual_availability,
            "is_minor": self.is_minor,
            "secondary_roles": self.secondary_roles,
        }

    def can_work(self, role: str) -> bool:
        return role == self.role or role in self.secondary_roles


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "y", "yes", "예")


def _split(value: str | None) -> list[str]:
    return [x.strip() for x in re.split(r"[;,·/]", value or "") if x.strip()]


def load_staff() -> list[Staff]:
    rows = list(csv.DictReader((data_dir() / "staff.csv").open(encoding="utf-8-sig")))
    staff = []
    for r in rows:
        s = Staff(
            staff_id=r["staff_id"],
            name=r["name"],
            role=r["role"],
            skill_level=r["skill_level"],
            employment=r["employment"],
            max_weekly_hours=float(r["max_weekly_hours"] or 0),
            usual_availability=r["usual_availability"],
            min_weekly_hours=float(r.get("min_weekly_hours") or 0),
            hourly_wage=int(float(r.get("hourly_wage") or 0)),
            is_minor=_truthy(r.get("is_minor")),
            secondary_roles=_split(r.get("secondary_roles")),
        )
        s.availability = parse_availability(s.usual_availability)
        staff.append(s)
    return staff


def load_constraints() -> dict[str, Any]:
    raw = json.loads((data_dir() / "manager_constraints.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def load_forecast() -> dict[date, dict[str, Any]]:
    path = data_dir() / "demand_forecast.csv"
    if not path.exists():
        return {}
    return {
        parse_date(r["date"]): {
            "adjustment_pct": float(r["adjustment_pct"] or 0),
            "reason": r.get("reason", ""),
        }
        for r in csv.DictReader(path.open(encoding="utf-8-sig"))
    }


def _optional_csv(name: str) -> list[dict[str, str]]:
    path = data_dir() / name
    if not path.exists():
        return []
    return list(csv.DictReader(path.open(encoding="utf-8-sig")))


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def load_preferences() -> dict[str, dict[str, Any]]:
    """직원 선호. open/close/weekend 는 '선호' | '가능' | '불가'(가능 시간 안이라도 되도록 피함)."""
    out = {}
    for r in _optional_csv("staff_preferences.csv"):
        out[r["staff_id"]] = {
            "open": (r.get("open_shift") or "가능").strip(),
            "close": (r.get("close_shift") or "가능").strip(),
            "weekend": (r.get("weekend") or "가능").strip(),
            "avoid_roles": _split(r.get("avoid_roles")),
            "max_consecutive_pref": _num(r.get("max_consecutive_pref")),
            "satisfaction": _num(r.get("recent_satisfaction")),
        }
    return out


def load_fairness() -> dict[str, dict[str, float]]:
    out = {}
    for r in _optional_csv("fairness_history.csv"):
        out[r["staff_id"]] = {
            k: _num(r.get(k)) or 0.0 for k in ("weekend_shifts", "open_shifts", "close_shifts")
        }
    return out


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(json.loads(line))
    return out


def _status_overrides() -> dict[str, dict[str, Any]]:
    path = state_dir() / "request_status.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def load_requests() -> list[dict[str, Any]]:
    overrides = _status_overrides()
    requests = []
    for r in _read_jsonl(data_dir() / "requests.jsonl"):
        r = {**r, **overrides.get(r["request_id"], {})}
        requests.append(r)
    return requests


def submitted_by(r: dict[str, Any], as_of: str | None) -> bool:
    """as_of(ISO 시각) 이전에 접수된 요청인지. as_of 가 없으면 모두 포함 (이벤트 재생용)."""
    if not as_of or not r.get("submitted_at"):
        return True
    return datetime.fromisoformat(r["submitted_at"]) <= datetime.fromisoformat(as_of)


def request_dates(r: dict[str, Any]) -> list[date]:
    if r.get("date"):
        return [parse_date(r["date"])]
    if r.get("effective_from"):
        start = parse_date(r["effective_from"])
        end = (
            parse_date(r["effective_to"]) if r.get("effective_to") else start + timedelta(days=365)
        )
        return [start, end]
    return []


def request_in_week(r: dict[str, Any], week_start: str) -> bool:
    days = week_dates(week_start)
    if r["type"] == "availability_change":
        start = parse_date(r["effective_from"])
        end = parse_date(r["effective_to"]) if r.get("effective_to") else date.max
        return start <= days[-1] and end >= days[0]
    return bool(r.get("date")) and days[0] <= parse_date(r["date"]) <= days[-1]


def set_request_status(request_ids: list[str], status: str, note: str = "") -> None:
    overrides = _status_overrides()
    now = datetime.now().isoformat(timespec="seconds")
    for rid in request_ids:
        overrides[rid] = {
            "status": status,
            "status_updated_at": now,
            **({"status_note": note} if note else {}),
        }
    _write_json(state_dir() / "request_status.json", overrides)


# ---- 근무표 -----------------------------------------------------------------------


def load_schedule(week_start: str) -> dict[str, Any] | None:
    """에이전트가 공지한 것(상태 폴더)을 먼저, 없으면 데이터 폴더의 기존 근무표."""
    for path in (
        state_dir() / "published" / f"{week_start}.json",
        data_dir() / "schedules" / f"{week_start}.json",
    ):
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    return None


def save_published(schedule: dict[str, Any]) -> Path:
    path = state_dir() / "published" / f"{schedule['week_start']}.json"
    _write_json(path, schedule)
    return path


def save_draft(draft: dict[str, Any]) -> Path:
    path = state_dir() / "drafts" / f"{draft['draft_id']}.json"
    _write_json(path, draft)
    return path


def load_draft(draft_id: str) -> dict[str, Any] | None:
    path = state_dir() / "drafts" / f"{draft_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def list_drafts() -> list[dict[str, Any]]:
    folder = state_dir() / "drafts"
    if not folder.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def load_holds() -> dict[str, dict[str, Any]]:
    """주(week_start) → '지금은 공지하지 않음'으로 정한 시각·이유. 후속 공지 요청을 막는 데 쓴다."""
    path = state_dir() / "holds.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_holds(holds: dict[str, dict[str, Any]]) -> None:
    _write_json(state_dir() / "holds.json", holds)


def load_urgent_log() -> dict[str, dict[str, Any]]:
    """긴급 휴무 처리 기록 (직원|날짜 → 처리 결과). 같은 긴급 휴무를 두 번 처리하지 않으려고 쓴다."""
    path = state_dir() / "urgent_absences.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def record_urgent(key: str, entry: dict[str, Any]) -> None:
    log = load_urgent_log()
    log[key] = {**log.get(key, {}), **entry}
    _write_json(state_dir() / "urgent_absences.json", log)


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
