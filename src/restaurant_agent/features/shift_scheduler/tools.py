"""기능 3 도구.

시그니처와 docstring 은 LLM 이 읽는 도구 설명이다. 계산은 engine.py 가 결정적으로 하고,
LLM 은 결과를 읽고 사장님께 설명·제안하는 역할만 한다.

관리자 영역(직원 평가, 근태 평가, 직원 간 불화)은 에이전트가 만들거나 고치지 않는다.
사장님이 data 파일로 입력한 것을 load_manager_constraints 로 읽기만 한다.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from langchain_core.tools import tool

from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E


def _error(tool_name: str, exc: Exception) -> dict[str, Any]:
    return {"status": "error", "tool": tool_name, "message": str(exc)}


# ---- 직원 요청 처리 방향 (모델 판단 전에 코드가 정한다) -----------------------------


def _request_next_step(r: dict[str, Any], week_start: str) -> tuple[str, str]:
    status = r.get("status", "pending")
    if status in ("applied", "rejected", "cancelled"):
        return "no_change", f"{r['request_id']}는 이미 {status}입니다. 근무표를 바꾸지 않습니다."
    dates = D.request_dates(r)
    submitted = r.get("submitted_at")
    if submitted and dates and max(dates) < datetime.fromisoformat(submitted).date():
        return (
            "past_date",
            "요청 날짜가 이미 지났습니다. 근무표를 고치거나 공지하지 않습니다. "
            "사장님께 근태 기록(병결 인정 여부 등)만 안내합니다.",
        )
    if not D.load_schedule(week_start):
        same_day = [
            o["request_id"]
            for o in D.load_requests()
            if o["request_id"] != r["request_id"]
            and o.get("type") == "day_off"
            and o.get("status", "pending") in ("pending", "applied")
            and r.get("date")
            and o.get("date") == r.get("date")
        ]
        note = (
            f"{week_start} 주 근무표가 아직 없습니다. 지금은 초안·공지를 만들지 않고, "
            "주간 근무표를 만들 때 반영합니다."
        )
        if r.get("type") == "swap":
            note += " 교대(swap)는 맞바꿀 근무가 아직 없어 지금 반영할 수 없습니다. 근무 가능 시간 안이면 주간 초안 때 다시 봅니다."
        if same_day:
            note += f" 같은 날 휴무 요청이 더 있습니다({', '.join(same_day)}): 인원이 모자랄 수 있습니다."
        return "wait_for_weekly_draft", note
    return "draft_change", "공지된 근무표에서 바뀌어야 하는 칸만 고친 수정안을 만듭니다."


def _hold_week(week_start: str, request_id: str, reason: str) -> None:
    """이 주는 지금 공지하지 않기로 했다고 남긴다. 후속 조치(pending_publish)가 공지를 다시 묻지 않게."""
    holds = D.load_holds()
    holds[week_start] = {
        "held_at": datetime.now(UTC).isoformat(),
        "request_id": request_id,
        "reason": reason,
    }
    D.save_holds(holds)


def _held_since(week_start: str, since: datetime) -> bool:
    hold = D.load_holds().get(week_start)
    return bool(hold) and datetime.fromisoformat(hold["held_at"]) >= since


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
    결과의 week_start 로 다른 도구를 부르면 된다.

    next_step 을 꼭 따른다 (코드가 정한 처리 방향):
    - draft_change: 공지된 근무표가 있는 주 → 수정안을 만들고 검사한다.
    - no_change: 이미 applied/rejected/cancelled → 근무표를 다시 만들지 않는다.
    - past_date: 요청 날짜가 접수 시각보다 이미 지났음 → 근무표를 고치거나 공지하지 않고 근태 기록만 안내.
    - wait_for_weekly_draft: 그 주 근무표가 아직 없음 → 지금 초안·공지를 만들지 않고, 주간 근무표를
      만들 때 반영된다고 안내한다 (같은 날 겹치는 휴무가 있으면 메모로 알린다).
    """
    try:
        for r in D.load_requests():
            if r["request_id"] == request_id:
                anchor = D.request_dates(r)[0]
                week_start = anchor.fromordinal(anchor.toordinal() - anchor.weekday()).isoformat()
                step, note = _request_next_step(r, week_start)
                if step in ("past_date", "wait_for_weekly_draft"):
                    _hold_week(week_start, request_id, step)
                return {
                    "status": "ok",
                    "request": r,
                    "week_start": week_start,
                    "next_step": step,
                    "next_step_note": note,
                }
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


@tool
def check_event_staffing(
    date: str,
    delivery_pct: float = 0.0,
    dine_in_pct: float = 0.0,
    total_pct: float | None = None,
    draft_id: str | None = None,
) -> dict[str, Any]:
    """동네 일정 등으로 그날(date) 손님이 늘거나 줄 때, 그날 근무 인원이 맞는지 점검한다 (읽기 전용).

    주방 필요 인원은 매출 합계(total_pct, 없으면 배달·내방 평균), 홀은 내방(dine_in_pct) 증감으로 다시 센다.
    draft_id 를 주면 그 초안을, 없으면 그 주에 공지된 근무표를 본다.
    결과 status: short(모자람) / surplus(남음) / enough(맞음) / no_schedule(아직 근무표 없음) / closed(휴무일).
    shortages 와 call_suggestions(일용직 예상 비용·본인 동의 시 가능한 직원)는 그날 칸만.
    """
    try:
        return E.check_event_staffing(date, delivery_pct, dine_in_pct, total_pct, draft_id)
    except Exception as exc:  # noqa: BLE001
        return _error("check_event_staffing", exc)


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


@tool
def handle_urgent_absence(
    staff_id: str,
    date: str,
    shift_id: str | None = None,
    reason: str = "",
    reported_at: str | None = None,
    avoid_day_workers: bool = False,
) -> dict[str, Any]:
    """공지된 근무표가 있는데 직원이 당일·전날 갑자기 못 나올 때(긴급 휴무), 그 칸만 대타를 찾는다.

    date: 못 나오는 날(YYYY-MM-DD). shift_id: 그 근무조만 빠지면 지정(없으면 그날 근무 전부).
    reported_at: 연락받은 시각(ISO, 이벤트 시각). 다른 칸은 건드리지 않는다.
    대타 후보는 쉬는 직원 중 가능 시간·법정 기준(연소자 22시·1일 7시간, 주 52시간, 7일 연속)·
    계약 상한·관리자 제약을 지키는 사람이고, 본래 역할 → 겸직 순으로 고른다.

    status:
    - covered / partially_covered: draft_id 가 있다. publish_schedule(draft_id) 로 바뀐 사람에게만
      알리는 공지 승인을 요청한다. cover_requests 는 대타에게 보낼 요청 문장.
      partially_covered 면 gaps(못 채운 칸)도 같이 보고한다.
    - no_cover: 대타 없음. gaps 의 호출 비용(estimated_cost_krw), ask_if_agreed(본인 동의 시 가능),
      owner_fill_in(사장님이 직접 들어가는 안)을 보고하고 공지하지 않는다.
    - no_published_schedule: 공지된 근무표가 없다 → 일반 요청처럼 주간 초안 흐름으로 처리.
    - not_scheduled: 그날 근무가 없다 → 변경 없음.
    - duplicate: 같은 직원·같은 날짜를 이미 처리했다 → 다시 처리하지 않는다.
    absence.reason_private(사유)는 직원 공지·대타 요청 문장에 쓰지 않는다.
    avoid_day_workers: 사장님 말(기억한 지침)이나 프로필에 '일용직·단기 알바는 부르지 마'가 있으면
    True. 일용직은 대타 후보에서 빠진다. covers[].day_worker 가 true 면 일용직 대타다.
    """
    from restaurant_agent.core.profile import owner_forbids_day_workers

    # 모델이 깜빡해도 사장님이 남긴 '일용직은 부르지 마'는 코드가 지킨다
    avoid_day_workers = avoid_day_workers or owner_forbids_day_workers()
    try:
        result = E.plan_urgent_absence(
            staff_id, date, shift_id, reason, reported_at, avoid_day_workers
        )
    except Exception as exc:  # noqa: BLE001
        return _error("handle_urgent_absence", exc)
    impact = _sales_impact(result, staff_id, date, reported_at)
    if impact:
        result["sales_impact"] = impact
    return result


def _sales_impact(
    result: dict[str, Any], staff_id: str, date: str, reported_at: str | None
) -> dict[str, Any] | None:
    """빈 칸이 남으면 매장 트윈(store_twin)으로 그날 매출·발주 영향을 바로 붙인다.

    모델이 트윈을 따로 부르지 않아도 사장님 보고에 시간대별 손실·호출 vs 발주 판단이 빠지지 않게.
    트윈이 없거나 계산에 실패하면 근무표 처리는 그대로 돌려준다.
    """
    if result.get("status") not in ("partially_covered", "no_cover"):
        return None
    try:
        from restaurant_agent.features.store_twin import tools as twin
    except ImportError:
        return None
    try:
        return twin.impact_summary(staff_id, date, reported_at)
    except Exception:  # noqa: BLE001
        return None


@tool
def cancel_urgent_absence(
    staff_id: str, date: str, reported_at: str | None = None
) -> dict[str, Any]:
    """긴급 휴무를 취소한다 (직원이 결국 나올 수 있다고 다시 연락한 경우).

    status:
    - restored: 대타 공지 전이었다 → 공지된 근무표 그대로, 공지할 것 없음
    - cover_kept: 대타를 이미 공지했다 → 근무표는 그대로 두고 사장님 판단에 맡긴다고 보고
    - duplicate / not_found: 변경 없음 한 줄
    결과의 twin_effects 에는 결근 때문에 했던 일(일용직 호출 요청, 줄인 발주)과 되돌릴 일이 있다.
    줄인 발주가 있으면 실행이 끝난 뒤 되돌릴지 사장님 승인을 따로 묻는다.
    """
    try:
        result = E.cancel_urgent_absence(staff_id, date, reported_at)
    except Exception as exc:  # noqa: BLE001
        return _error("cancel_urgent_absence", exc)
    if result["status"] in ("restored", "cover_kept"):
        try:
            from restaurant_agent.features.store_twin import tools as twin

            result["twin_effects"] = twin.cancellation_effects(staff_id, date)
        except Exception:  # noqa: BLE001
            pass
    return result


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


def _publish(draft_id: str, message_to_staff: str = "") -> dict[str, Any]:
    draft = D.load_draft(draft_id)
    if not draft:
        return {"status": "not_found", "draft_id": draft_id}
    errors = E.publish_blockers(draft)
    if errors:
        return {"status": "blocked", "draft_id": draft_id, "issues": errors}
    if draft.get("kind") == "urgent_absence":
        return _publish_urgent(draft, message_to_staff)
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


def _publish_urgent(draft: dict[str, Any], message_to_staff: str) -> dict[str, Any]:
    """긴급 휴무 수정안 공지: 근무표 전체가 아니라 바뀐 사람(빠진 직원 + 대타)에게만 알린다."""
    urgent = draft["urgent"]
    published = {
        "week_start": draft["week_start"],
        "status": "published",
        "published_at": datetime.now().isoformat(timespec="seconds"),
        "source_draft_id": draft["draft_id"],
        "assignments": draft["assignments"],
    }
    path = D.save_published(published)
    notice = "\n".join(
        [urgent["head"]]
        + ([message_to_staff.strip()] if message_to_staff.strip() else [])
        + urgent["notice_lines"]
    )
    staff_id, day = urgent["key"].split("|")
    outbox = D.state_dir() / "outbox" / f"{draft['week_start']}-urgent-{staff_id}-{day}.txt"
    outbox.parent.mkdir(parents=True, exist_ok=True)
    outbox.write_text(notice, encoding="utf-8")
    D.record_urgent(
        urgent["key"], {"status": "published", "published_at": published["published_at"]}
    )
    return {
        "status": "published",
        "week_start": draft["week_start"],
        "saved_to": str(path),
        "applied_requests": [],
        "rejected_requests": [],
        "notice_to": urgent["notify_only"],
        "notice": notice,
    }


@tool
def publish_schedule(draft_id: str, message_to_staff: str = "") -> dict[str, Any]:
    """근무표를 확정하고 직원들에게 공지한다. 실행 전 사장님 승인이 필요하다.

    긴급 휴무 수정안(handle_urgent_absence 의 draft_id)이면 근무표 전체가 아니라 바뀐 사람
    (빠진 직원 + 대타)에게만 알리고, 공지된 근무표에 원래 있던 error 는 막지 않는다.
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
        if _held_since(draft["week_start"], since):
            continue  # 이번 실행에서 '지금은 공지 안 함'으로 정한 주 (직원 요청: 근무표 없는 주·지난 날짜)
        if E.publish_blockers(draft):
            continue
        report = E.validate(draft)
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
        if draft.get("kind") == "urgent_absence":
            u = draft["urgent"]
            message = ""
            description = (
                f"긴급 휴무 대타 수정안({draft_id})이 아직 공지되지 않았습니다. "
                f"{', '.join(u['notify_only'])}에게만 알릴까요? " + " / ".join(u["notice_lines"])
            )
        else:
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
    check_event_staffing,
    generate_shift_draft,
    validate_schedule,
    handle_urgent_absence,
    cancel_urgent_absence,
    publish_schedule,
]

APPROVAL_REQUIRED = ("publish_schedule",)
