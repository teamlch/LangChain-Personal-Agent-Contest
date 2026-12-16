"""기능 3 도구.

시그니처와 docstring 은 LLM 이 읽는 도구 설명이다. 계산은 engine.py 가 결정적으로 하고,
LLM 은 결과를 읽고 사장님께 설명·제안하는 역할만 한다.

관리자 영역(직원 평가, 근태 평가, 직원 간 불화)은 에이전트가 만들거나 고치지 않는다.
사장님이 data 파일로 입력한 것을 load_manager_constraints 로 읽기만 한다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from langchain_core.tools import tool

from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E


def _error(tool_name: str, exc: Exception) -> dict[str, Any]:
    return {"status": "error", "tool": tool_name, "message": str(exc)}


# ---- 읽기 도구 ----------------------------------------------------------------


@tool
def load_staff_roster() -> dict[str, Any]:
    """직원 명단: 역할(주방/홀), 숙련도(senior/junior), 고용 형태, 주간 최소·최대 근무시간,
    평소 근무 가능 시간, 연소자 여부. 근무표를 짜거나 교대 후보를 찾기 전에 먼저 본다."""
    try:
        staff = D.load_staff()
        return {"status": "ok", "count": len(staff), "staff": [s.public() for s in staff]}
    except Exception as exc:  # noqa: BLE001
        return _error("load_staff_roster", exc)


@tool
def load_staff_requests(week_start: str, status: str = "pending") -> dict[str, Any]:
    """week_start(YYYY-MM-DD, 월요일) 주에 해당하는 직원 요청을 조회한다.

    status: pending(미처리) / applied(이미 근무표에 반영됨) / rejected / all
    type: day_off(휴무), availability_change(근무 가능 시간 변경), swap(같은 날 근무 맞교대)
    이미 applied 인 요청에 대한 이벤트라면 다시 근무표를 바꾸지 않는다.
    """
    try:
        D.week_dates(week_start)
        rows = [r for r in D.load_requests() if D.request_in_week(r, week_start)]
        if status != "all":
            rows = [r for r in rows if r.get("status", "pending") == status]
        return {"status": "ok", "week_start": week_start, "count": len(rows), "requests": rows}
    except Exception as exc:  # noqa: BLE001
        return _error("load_staff_requests", exc)


@tool
def get_staff_request(request_id: str) -> dict[str, Any]:
    """요청 하나를 ID(예: R-001)로 조회한다. 이벤트에 request_id 만 있을 때 쓴다.
    결과의 week_start 로 다른 도구를 부르면 된다."""
    try:
        for r in D.load_requests():
            if r["request_id"] == request_id:
                anchor = D.request_dates(r)[0]
                week_start = anchor.fromordinal(anchor.toordinal() - anchor.weekday()).isoformat()
                return {"status": "ok", "request": r, "week_start": week_start}
        return {"status": "not_found", "request_id": request_id}
    except Exception as exc:  # noqa: BLE001
        return _error("get_staff_request", exc)


@tool
def load_manager_constraints() -> dict[str, Any]:
    """사장님이 직접 입력한 배치 규칙을 읽는다 (읽기 전용).

    근무조(시간), 요일별 기본 필요 인원, 함께 배치하지 않을 직원 쌍(do_not_pair),
    근무조별 최소 숙련자 수, 마감조 조건, 직원별 주간 근무시간 상한.
    평가·근태·불화의 '이유'는 담지 않고 규칙만 담는다. 이유를 추측하거나 공지에 쓰지 않는다.
    """
    try:
        return {"status": "ok", "constraints": D.load_constraints()}
    except Exception as exc:  # noqa: BLE001
        return _error("load_manager_constraints", exc)


@tool
def load_current_schedule(week_start: str) -> dict[str, Any]:
    """week_start 주에 이미 확정·공지된 근무표를 조회한다. 없으면 status=none.
    있으면 요청 반영 시 바뀌어야 하는 칸만 고친다 (generate_shift_draft keep_existing=True)."""
    try:
        schedule = D.load_schedule(week_start)
        if not schedule:
            return {"status": "none", "week_start": week_start}
        return {
            "status": "ok",
            "week_start": week_start,
            "published_at": schedule.get("published_at"),
            "table": E.to_table(schedule),
            "per_staff": E.per_staff(schedule),
        }
    except Exception as exc:  # noqa: BLE001
        return _error("load_current_schedule", exc)


@tool
def estimate_staffing_needs(week_start: str, demand_adjustment_pct: float = 0.0) -> dict[str, Any]:
    """요일·근무조·역할(주방/홀)별 필요 인원을 추정한다.

    기본 인원(manager_constraints.base_staffing)에 수요 예측(demand_forecast.csv)과
    demand_adjustment_pct(이벤트 등으로 예상되는 수요 증감 %, 기능 2·기능 1 결과)를 더해 계산한다.
    """
    try:
        ctx = E.Context(week_start)
        needs = E.estimate_needs(ctx, demand_adjustment_pct)
        busy = sorted({n["date"] for n in needs if n["need"] > n["base"]})
        return {"status": "ok", "week_start": week_start, "busy_days": busy, "needs": needs}
    except Exception as exc:  # noqa: BLE001
        return _error("estimate_staffing_needs", exc)


# ---- 작성·검사 도구 -------------------------------------------------------------


@tool
def generate_shift_draft(
    week_start: str,
    keep_existing: bool = True,
    demand_adjustment_pct: float = 0.0,
    as_of: str | None = None,
) -> dict[str, Any]:
    """명단·요청·관리자 제약·필요 인원을 반영해 주간 근무표 초안을 만들고 draft_id 를 돌려준다.

    keep_existing: True 면 이미 공지된 근무표에서 바뀌어야 하는 칸만 다시 배정 (직원 혼란 최소화).
    demand_adjustment_pct: 바쁜 주라면 수요 증감(%)을 넣어 인원을 늘린다.
    as_of: 이벤트 발생 시각(ISO). 주면 그 시각까지 접수된 요청만 반영한다.
    결과의 unmet_requests 에는 들어줄 수 없는 요청과 이유, 대안(다른 날 휴무·교대 후보)이 있다.
    cross_role: 겸직 배치(예: 카운터 가능한 주방 직원을 홀로). call_suggestions: 남은 공백별
    일용직 호출 제안(예상 비용)과 본인 동의 시 가능한 직원.
    초안을 만든 뒤에는 반드시 validate_schedule 로 검사한다.
    """
    try:
        draft = E.generate_draft(week_start, keep_existing, demand_adjustment_pct, as_of)
        return {
            "status": "ok",
            "draft_id": draft["draft_id"],
            "week_start": week_start,
            "table": E.to_table(draft),
            "reflected_requests": draft["reflected_requests"],
            "unmet_requests": draft["unmet_requests"],
            "changes_from_published": draft["changes"],
            "fill_notes": draft["fill_notes"],
            "cross_role": draft["cross_role"],
            "call_suggestions": draft["call_suggestions"],
        }
    except Exception as exc:  # noqa: BLE001
        return _error("generate_shift_draft", exc)


@tool
def validate_schedule(draft_id: str) -> dict[str, Any]:
    """근무표 초안을 검사한다: 인원 공백, 숙련자 부족, 주간 근로시간 상한(법정 52시간·개인 상한),
    연소자 야간·1일 7시간, 휴무 요청 위반, 근무 가능 시간 위반, 7일 연속 근무, 관리자 제약 위반,
    반영 못 한 직원 요청. 예상 인건비(주휴수당 포함)와 직원별 주간 시간도 돌려준다.
    severity=error 가 있으면 공지하면 안 된다."""
    try:
        draft = D.load_draft(draft_id)
        if not draft:
            return {"status": "not_found", "draft_id": draft_id}
        return {"status": "ok", "draft_id": draft_id, **E.validate(draft)}
    except Exception as exc:  # noqa: BLE001
        return _error("validate_schedule", exc)


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


def _publish(draft_id: str, message_to_staff: str = "") -> dict[str, Any]:
    draft = D.load_draft(draft_id)
    if not draft:
        return {"status": "not_found", "draft_id": draft_id}
    report = E.validate(draft)
    if not report["ok"]:
        return {"status": "blocked", "draft_id": draft_id, "issues": report["issues"]}
    published = {
        "week_start": draft["week_start"],
        "status": "published",
        "published_at": datetime.now().isoformat(timespec="seconds"),
        "source_draft_id": draft_id,
        "assignments": draft["assignments"],
    }
    path = D.save_published(published)
    D.set_request_status(draft["reflected_requests"], "applied")
    rejected = [u["request_id"] for u in draft["unmet_requests"]]
    if rejected:
        D.set_request_status(rejected, "rejected", "근무표 공지 시 반영 불가")
    notice = (message_to_staff.strip() + "\n\n" if message_to_staff.strip() else "") + "\n".join(
        f"- {name}: " + ", ".join(days) for name, days in E.per_staff(published).items()
    )
    outbox = D.state_dir() / "outbox" / f"{draft['week_start']}.txt"
    outbox.parent.mkdir(parents=True, exist_ok=True)
    outbox.write_text(notice, encoding="utf-8")
    return {
        "status": "published",
        "week_start": draft["week_start"],
        "saved_to": str(path),
        "applied_requests": draft["reflected_requests"],
        "rejected_requests": rejected,
        "notice": notice,
    }


@tool
def publish_schedule(draft_id: str, message_to_staff: str = "") -> dict[str, Any]:
    """근무표를 확정하고 직원들에게 공지한다. 실행 전 사장님 승인이 필요하다.

    검사에서 error 가 있으면 공지하지 않고 blocked 를 돌려준다. 공지되면 반영된 요청은 applied,
    들어줄 수 없던 요청은 rejected 로 바뀐다. message_to_staff 에는 관리자 제약의 이유나
    직원 평가를 쓰지 않는다.
    """
    try:
        return _publish(draft_id, message_to_staff)
    except Exception as exc:  # noqa: BLE001
        return _error("publish_schedule", exc)


# ---- 꼭 해야 할 후속 조치 (core Feature.followups) ------------------------------------


def _md(iso: str) -> str:
    d = D.parse_date(iso)
    return f"{d.month}/{d.day}"


def _unpublished_drafts(since: datetime) -> list[dict[str, Any]]:
    """이번 실행(since 이후)에 만든 초안 중 주마다 마지막 것. 그 주 초안이 이미 공지됐으면 뺀다."""
    by_week: dict[str, list[dict[str, Any]]] = {}
    for draft in D.list_drafts():
        created = draft.get("created_at")
        if created and datetime.fromisoformat(created) >= since:
            by_week.setdefault(draft["week_start"], []).append(draft)
    out = []
    for week, drafts in sorted(by_week.items()):
        drafts.sort(key=lambda d: (d["created_at"], d["draft_id"]))
        published = D.load_schedule(week)
        if published and published.get("source_draft_id") in {d["draft_id"] for d in drafts}:
            continue  # 이번 실행에서 이미 공지함
        latest = drafts[-1]
        if published and not latest.get("changes"):
            continue  # 공지된 근무표와 달라진 칸이 없으면 알릴 것도 없음
        out.append(latest)
    return out


def pending_publish(since: datetime) -> list:
    """초안을 만들고 공지 승인 요청 없이 끝났으면, 검사에 error 가 없는 초안의 공지 승인을 대신 요청한다.

    모델이 publish_schedule 을 부르지 않고 '초안 완료'로 끝나도 사장님 승인 화면에 공지 요청이 꼭 뜬다.
    error 가 있는 초안은 공지하지 않는다 (모델이 고칠 점을 보고). 사장님이 거절하면 초안은 남고
    실행 기록에 거절(미공지)로 남는다. 같은 실행에서 이미 거절한 공지는 core 가 다시 묻지 않는다.
    """
    from restaurant_agent.core.feature import Followup

    out = []
    for draft in _unpublished_drafts(since):
        report = E.validate(draft)
        if not report["ok"]:
            continue
        draft_id, week = draft["draft_id"], draft["week_start"]
        days = D.week_dates(week)
        message = f"{_md(days[0].isoformat())}~{_md(days[-1].isoformat())} 근무표입니다. 확인 부탁드립니다."
        checks = []
        gaps = [i for i in report["issues"] if i["code"] == "coverage_gap"]
        if gaps:
            checks.append(f"인원 공백 {len(gaps)}칸")
        calls = draft.get("call_suggestions") or []
        if calls:
            cost = sum(c.get("estimated_cost_krw", 0) for c in calls)
            checks.append(f"호출 제안 {len(calls)}건(약 {cost:,}원)")
        if draft.get("unmet_requests"):
            checks.append(f"반영 못 한 요청 {len(draft['unmet_requests'])}건")
        if draft.get("changes"):
            checks.append(f"공지된 근무표에서 바뀐 칸 {len(draft['changes'])}개")
        description = (
            f"{_md(days[0].isoformat())} 주 근무표 초안({draft_id})이 아직 공지되지 않았습니다. "
            "직원 단톡방에 공지할까요?" + (" 확인할 점: " + ", ".join(checks) if checks else "")
        )
        out.append(
            Followup(
                name="publish_schedule",
                args={"draft_id": draft_id, "message_to_staff": message},
                description=description,
                execute=lambda d=draft_id, m=message: _publish(d, m),
            )
        )
    return out


TOOLS = [
    load_staff_roster,
    load_staff_requests,
    get_staff_request,
    load_manager_constraints,
    load_current_schedule,
    estimate_staffing_needs,
    generate_shift_draft,
    validate_schedule,
    publish_schedule,
]

APPROVAL_REQUIRED = ("publish_schedule",)
