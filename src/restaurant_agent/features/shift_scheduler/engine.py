"""근무표 계산 엔진 (LLM 없이 결정적으로 동작).

- estimate_needs: 기본 필요 인원 + 수요 예측/이벤트 보정
- generate_draft: 요청(휴무·교대·가능시간 변경)과 관리자 제약을 반영해 주간 초안 작성
- validate: 인원 공백·숙련자·노동 기준·관리자 제약·미반영 요청 검사

배정 단위는 '근무조 칸'(날짜 × 근무조 × 역할)이다. 같은 직원이 같은 날 이어지는 두 근무조에
들어가면 한 번의 근무(예: 15:00~24:00)로 합쳐 휴게시간과 근로시간을 계산한다.

칸에는 start/end 를 따로 줄 수 있다(근무조 일부만 근무). 이런 '부분 칸'은 계약시간을 맞추려고
필요 인원 위에 더 넣는 보충 근무에만 쓰고, 필요 인원 충족 여부는 근무조 전체를 덮는 칸만 센다.

배정 순서
1) 빈칸 채우기: 본래 역할 → 겸직 역할(secondary_roles) 순. 같은 조건이면 선호·공정성·궁합 점수로 고른다.
2) 휴무·교대 요청 반영
3) 계약시간 보충: 최소 계약시간에 못 미친 직원을 이어지는 시간에 붙여 넣고, 넘치는 만큼 잘라 낸다.
4) 그래도 남는 공백은 호출 제안(일용직·본인 동의 시 가능한 직원)으로 돌려준다.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from restaurant_agent.features.shift_scheduler import data as D

LEGAL_WEEKLY_MAX = 52.0  # 근로기준법 제50·53조: 주 40시간 + 연장 12시간
MINOR_WEEKLY_MAX = 35.0  # 제69조: 15세 이상 18세 미만 주 35시간
MINOR_DAILY_MAX = 7.0  # 제69조: 1일 7시간
MINOR_NIGHT_START, MINOR_NIGHT_END = 22 * 60, 6 * 60  # 제70조: 22:00~06:00 원칙적 금지
WEEKLY_HOLIDAY_PAY_HOURS = 15.0  # 주 15시간 이상이면 주휴수당 대상 (제55조, 제18조 제3항)
DEFAULT_MAX_CONSECUTIVE = 6  # 주 1회 유급휴일 → 7일 연속 근무 불가
STEP_MIN = 30  # 보충 근무를 자르는 단위
MIN_EXTRA_DAY_MIN = 120  # 보충을 위해 새로 출근시키는 날은 최소 2시간

# 운영 방침 가중치 기본값 (manager_constraints.json 의 policy_weights 로 덮어씀)
DEFAULT_WEIGHTS = {
    "preference": 3.0,  # 선호 오픈·마감·주말, 기피 포지션
    "weekend_fairness": 4.0,  # 최근 주말 근무가 많은 사람은 주말 칸에서 뒤로
    "consecutive_pref": 5.0,  # 본인이 원하는 최대 연속근무일 넘기지 않기
    "pairing": 4.0,  # 궁합 점수(+ 함께, - 떨어뜨리기)
    "holiday_pay_creep": 6.0,  # 계약 15시간 미만 직원이 15시간을 넘지 않게
}

Assignment = dict[str, Any]


# ---- 한 주 계산에 필요한 데이터 ------------------------------------------------------


class Context:
    def __init__(self, week_start: str, as_of: str | None = None):
        self.week_start = week_start
        self.as_of = as_of
        self.days = D.week_dates(week_start)
        self.staff = {s.staff_id: s for s in D.load_staff()}
        self.constraints = D.load_constraints()
        self.forecast = D.load_forecast()
        self.shifts = {
            s["id"]: {**s, "start_min": D.to_min(s["start"]), "end_min": D.to_min(s["end"])}
            for s in self.constraints["shifts"]
        }
        week_requests = [
            r
            for r in D.load_requests()
            if D.request_in_week(r, week_start) and D.submitted_by(r, as_of)
        ]
        self.requests = [
            r for r in week_requests if r.get("status", "pending") in ("pending", "applied")
        ]
        caps = self.constraints.get("weekly_hour_caps", {})
        self.caps = {
            sid: min(
                s.max_weekly_hours or LEGAL_WEEKLY_MAX,
                float(caps.get(sid, LEGAL_WEEKLY_MAX)),
                MINOR_WEEKLY_MAX if s.is_minor else LEGAL_WEEKLY_MAX,
            )
            for sid, s in self.staff.items()
        }
        self.do_not_pair = {frozenset(p) for p in self.constraints.get("do_not_pair", [])}
        self.max_consecutive = int(
            self.constraints.get("max_consecutive_days", DEFAULT_MAX_CONSECUTIVE)
        )
        self.prev_streak = self._previous_week_streak()
        self.prefs = D.load_preferences()
        self.fairness = D.load_fairness()
        self.weights = {**DEFAULT_WEIGHTS, **self.constraints.get("policy_weights", {})}
        self.pair_scores = {
            frozenset((a, b)): float(v) for a, b, v in self.constraints.get("pair_scores", [])
        }
        self.op_start = min(sh["start_min"] for sh in self.shifts.values())
        self.op_end = max(sh["end_min"] for sh in self.shifts.values())
        # 보충 근무를 붙일 수 있는 시간 범위 (오픈 준비·마감 정리 포함). 기본은 근무조 범위.
        window = self.constraints.get("work_window", {})
        self.win_start = D.to_min(window["start"]) if window.get("start") else self.op_start
        self.win_end = D.to_min(window["end"]) if window.get("end") else self.op_end

    def is_open(self, d: date) -> bool:
        business = self.constraints.get("business_days", D.WEEKDAYS)
        closed = set(self.constraints.get("closed_dates", []))
        return D.weekday_name(d) in business and d.isoformat() not in closed

    def day_type(self, d: date) -> str:
        holidays = self.constraints.get("holiday_dates", {})
        weekend = self.constraints.get("weekend_days", ["토", "일"])
        if d.isoformat() in holidays or D.weekday_name(d) in weekend:
            return "weekend"
        return "weekday"

    def day_off(self, sid: str, d: date) -> dict[str, Any] | None:
        for r in self.requests:
            if r["type"] == "day_off" and r["staff_id"] == sid and r.get("date") == d.isoformat():
                return r
        return None

    def availability(self, sid: str, d: date) -> list[tuple[int, int]]:
        windows = self.staff[sid].availability.get(d.weekday(), [])
        for r in self.requests:
            if r["type"] != "availability_change" or r["staff_id"] != sid:
                continue
            start = D.parse_date(r["effective_from"])
            end = D.parse_date(r["effective_to"]) if r.get("effective_to") else date.max
            if start <= d <= end:
                windows = D.parse_availability(r["new_availability"]).get(d.weekday(), [])
        return windows

    def is_available(
        self, sid: str, d: date, shift_id: str, span: tuple[int, int] | None = None
    ) -> bool:
        sh = self.shifts[shift_id]
        start, end = span or (sh["start_min"], sh["end_min"])
        return any(a <= start and end <= b for a, b in self.availability(sid, d))

    def shift_label(self, shift_id: str) -> str:
        sh = self.shifts[shift_id]
        return f"{sh['name']} {sh['start']}-{sh['end']}"

    def _previous_week_streak(self) -> dict[str, int]:
        """지난주 일요일까지 이어진 연속 근무일 수 (연속 근무 검사용)."""
        prev = D.load_schedule((self.days[0] - timedelta(days=7)).isoformat())
        if not prev:
            return {}
        worked: dict[str, set[str]] = defaultdict(set)
        for a in prev.get("assignments", []):
            worked[a["staff_id"]].add(a["date"])
        streak = {}
        for sid, dates in worked.items():
            n, d = 0, self.days[0] - timedelta(days=1)
            while d.isoformat() in dates:
                n += 1
                d -= timedelta(days=1)
            streak[sid] = n
        return streak


def span(ctx: Context, a: Assignment) -> tuple[int, int]:
    """칸의 실제 근무 구간(분). start/end 가 있으면 근무조 일부만 근무."""
    sh = ctx.shifts[a["shift_id"]]
    start = D.to_min(a["start"]) if a.get("start") else sh["start_min"]
    end = D.to_min(a["end"]) if a.get("end") else sh["end_min"]
    return start, end


def covers_shift(ctx: Context, a: Assignment) -> bool:
    sh = ctx.shifts[a["shift_id"]]
    s, e = span(ctx, a)
    return s <= sh["start_min"] and sh["end_min"] <= e


# ---- 필요 인원 ---------------------------------------------------------------------


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def estimate_needs(ctx: Context, demand_adjustment_pct: float = 0.0) -> list[dict[str, Any]]:
    """날짜 × 근무조 × 역할별 필요 인원.

    보정(%) = 수요 예측 파일의 그날 증감 + demand_adjustment_pct(이벤트 등).
    필요 인원 = 기본 인원 × (1 + 보정/100) 반올림. 기본 인원이 1 이상이면 최소 1명은 유지.
    """
    base = ctx.constraints["base_staffing"]
    min_senior = ctx.constraints.get("min_senior_per_shift", {})
    closing_needs_senior = "senior" in ctx.constraints.get("closing_shift_requires", [])
    rows = []
    for d in ctx.days:
        if not ctx.is_open(d):
            continue
        fc = ctx.forecast.get(d, {})
        adj = fc.get("adjustment_pct", 0.0) + demand_adjustment_pct
        dtype = ctx.day_type(d)
        for shift_id, roles in base[dtype].items():
            for role, n in roles.items():
                need = _round_half_up(n * (1 + adj / 100))
                if n >= 1:
                    need = max(1, need)
                rows.append(
                    {
                        "date": d.isoformat(),
                        "weekday": D.weekday_name(d),
                        "day_type": dtype,
                        "shift_id": shift_id,
                        "shift": ctx.shift_label(shift_id),
                        "role": role,
                        "base": n,
                        "adjustment_pct": round(adj, 1),
                        "adjustment_reason": fc.get("reason", ""),
                        "need": need,
                        "senior_need": int(min_senior.get(role, 0)),
                        "closing_needs_senior": bool(ctx.shifts[shift_id].get("closing"))
                        and closing_needs_senior,
                    }
                )
    return rows


# ---- 근무 합치기·시간 계산 -------------------------------------------------------------


def staff_days(ctx: Context, assignments: list[Assignment]) -> dict[tuple[str, str], list[dict]]:
    """(직원, 날짜) → 합쳐진 근무 구간 [{start, end, break, paid_min}]."""
    blocks: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    for a in assignments:
        blocks[(a["staff_id"], a["date"])].append(span(ctx, a))
    merged: dict[tuple[str, str], list[dict]] = {}
    for key, spans in blocks.items():
        spans.sort()
        pieces: list[list[int]] = []
        for s, e in spans:
            if pieces and s <= pieces[-1][1]:
                pieces[-1][1] = max(pieces[-1][1], e)
            else:
                pieces.append([s, e])
        merged[key] = []
        for s, e in pieces:
            brk = D.required_break_min(e - s)
            merged[key].append({"start": s, "end": e, "break": brk, "paid_min": e - s - brk})
    return merged


def weekly_hours(ctx: Context, assignments: list[Assignment]) -> dict[str, float]:
    hours: dict[str, float] = defaultdict(float)
    for (sid, _), pieces in staff_days(ctx, assignments).items():
        hours[sid] += sum(p["paid_min"] for p in pieces) / 60
    return dict(hours)


def _max_streak(ctx: Context, sid: str, worked: set[str]) -> int:
    run = ctx.prev_streak.get(sid, 0)
    best = run
    for d in ctx.days:
        run = run + 1 if d.isoformat() in worked else 0
        best = max(best, run)
    return best


def _overlaps(x: tuple[int, int], y: tuple[int, int]) -> bool:
    return x[0] < y[1] and y[0] < x[1]


def _minor_night(sp: tuple[int, int]) -> bool:
    return sp[1] > MINOR_NIGHT_START or sp[0] < MINOR_NIGHT_END


# ---- 배정 가능 여부 ----------------------------------------------------------------------


def blockers(
    ctx: Context,
    assignments: list[Assignment],
    sid: str,
    d: date,
    shift_id: str,
    role: str,
    sp: tuple[int, int] | None = None,
    allow_secondary: bool = False,
) -> list[str]:
    """sid 를 (d, shift_id, role) 칸에 넣을 수 없는 이유. 빈 목록이면 배정 가능.

    sp: 근무조 일부만 넣을 때의 구간(분). allow_secondary: 겸직 역할도 허용.
    """
    s = ctx.staff[sid]
    ds = d.isoformat()
    sh = ctx.shifts[shift_id]
    sp = sp or (sh["start_min"], sh["end_min"])
    reasons = []
    if s.role != role and not (allow_secondary and role in s.secondary_roles):
        reasons.append(f"역할 다름({s.role})")
    partial = sp != (sh["start_min"], sh["end_min"])
    if any(
        a["staff_id"] == sid
        and a["date"] == ds
        and (
            a["shift_id"] == shift_id
            # 근무조끼리는 겹쳐도(인수인계 시간) 이어 붙일 수 있다. 부분 칸만 실제 구간으로 본다.
            or ((partial or a.get("start") or a.get("end")) and _overlaps(span(ctx, a), sp))
        )
        for a in assignments
    ):
        reasons.append("이미 같은 근무조")
    if ctx.day_off(sid, d):
        reasons.append("휴무 요청")
    if not ctx.is_available(sid, d, shift_id, sp):
        reasons.append("근무 가능 시간 아님")
    if s.is_minor and _minor_night(sp):
        reasons.append("연소자 야간(22시~06시) 근무 불가")
    trial = assignments + [_cell(ctx, ds, shift_id, sid, role, sp)]
    day_paid = sum(p["paid_min"] for p in staff_days(ctx, trial).get((sid, ds), [])) / 60
    if s.is_minor and day_paid > MINOR_DAILY_MAX:
        reasons.append(f"연소자 1일 {MINOR_DAILY_MAX:g}시간 초과")
    week = weekly_hours(ctx, trial).get(sid, 0)
    if week > ctx.caps[sid] + 1e-9:
        reasons.append(f"주간 상한 {ctx.caps[sid]:g}시간 초과({week:g}시간)")
    worked = {a["date"] for a in trial if a["staff_id"] == sid}
    if _max_streak(ctx, sid, worked) > ctx.max_consecutive:
        reasons.append(f"연속 근무 {ctx.max_consecutive}일 초과")
    for a in assignments:
        if a["date"] != ds or a["staff_id"] == sid:
            continue
        pair = frozenset((sid, a["staff_id"]))
        if pair in ctx.do_not_pair and _overlaps(span(ctx, a), sp):
            reasons.append(f"관리자 제약: {a['staff_id']}와 같은 시간대 배치 금지")
    return reasons


def _cell(
    ctx: Context, ds: str, shift_id: str, sid: str, role: str, sp: tuple[int, int] | None = None
) -> Assignment:
    a: Assignment = {"date": ds, "shift_id": shift_id, "staff_id": sid, "role": role}
    sh = ctx.shifts[shift_id]
    if sp and sp != (sh["start_min"], sh["end_min"]):
        a["start"], a["end"] = D.to_hhmm(sp[0]), D.to_hhmm(sp[1])
    if role != ctx.staff[sid].role:
        a["cross_role"] = True
    return a


def _slot(
    ctx: Context, assignments: list[Assignment], ds: str, shift_id: str, role: str
) -> list[Assignment]:
    """필요 인원으로 세는 칸 (근무조 전체를 덮는 칸만, 보충용 부분 칸은 제외)."""
    return [
        a
        for a in assignments
        if a["date"] == ds
        and a["shift_id"] == shift_id
        and a["role"] == role
        and covers_shift(ctx, a)
    ]


def _seniors(
    ctx: Context, assignments: list[Assignment], ds: str, shift_id: str, role: str | None = None
) -> int:
    return sum(
        1
        for a in assignments
        if a["date"] == ds
        and a["shift_id"] == shift_id
        and (role is None or a["role"] == role)
        and ctx.staff[a["staff_id"]].is_senior
    )


def _streak_if_added(ctx: Context, assignments: list[Assignment], sid: str, ds: str) -> int:
    worked = {a["date"] for a in assignments if a["staff_id"] == sid} | {ds}
    run, best = ctx.prev_streak.get(sid, 0), 0
    for d in ctx.days:
        run = run + 1 if d.isoformat() in worked else 0
        if d.isoformat() == ds:
            best = run
    # ds 이후로 이어지는 날까지 포함한 연속 길이
    d = D.parse_date(ds) + timedelta(days=1)
    while d.isoformat() in worked:
        best += 1
        d += timedelta(days=1)
    return best


def soft_cost(
    ctx: Context,
    assignments: list[Assignment],
    sid: str,
    ds: str,
    shift_id: str,
    role: str,
    added_hours: float = 0.0,
    sp: tuple[int, int] | None = None,
) -> tuple[float, list[str]]:
    """운영 방침(가중치)·직원 선호·최근 만족도·공정성·궁합으로 매긴 비용. 작을수록 좋다.

    선호 데이터가 없으면 0. 이유 목록은 초안 설명에 쓴다.
    """
    w = ctx.weights
    p = ctx.prefs.get(sid)
    cost, why = 0.0, []
    d = D.parse_date(ds)
    sh = ctx.shifts[shift_id]
    sp = sp or (sh["start_min"], sh["end_min"])
    weekend = ctx.day_type(d) == "weekend"
    if p:
        # 최근 만족도가 낮을수록 그 사람의 선호를 더 무겁게 (만족도 4 기준, 0.5~2배)
        sat = p.get("satisfaction")
        factor = min(2.0, max(0.5, 1 + (4 - sat) / 2)) if sat else 1.0
        pref = 0.0
        checks = [
            ("open", sp[0] <= ctx.op_start, "오픈"),
            ("close", bool(sh.get("closing")) and sp[1] >= sh["end_min"], "마감"),
            ("weekend", weekend, "주말"),
        ]
        for key, applies, label in checks:
            if not applies:
                continue
            if p[key] == "불가":
                pref += 2.0
                why.append(f"{label} 기피")
            elif p[key] == "선호":
                pref -= 0.5
        if role in p["avoid_roles"]:
            pref += 2.0
            why.append(f"{role} 기피")
        cost += w["preference"] / 3 * pref * factor
        cap = p.get("max_consecutive_pref")
        if cap and _streak_if_added(ctx, assignments, sid, ds) > cap:
            cost += w["consecutive_pref"] / 5 * 2
            why.append(f"희망 연속근무 {cap:g}일 초과")
    if weekend and ctx.fairness:
        counts = [f["weekend_shifts"] for f in ctx.fairness.values()]
        mean = sum(counts) / len(counts)
        mine = ctx.fairness.get(sid, {}).get("weekend_shifts", mean)
        cost += w["weekend_fairness"] / 4 * (mine - mean) / 4
    for a in assignments:
        if a["date"] == ds and a["staff_id"] != sid:
            v = ctx.pair_scores.get(frozenset((sid, a["staff_id"])))
            if v and _overlaps(span(ctx, a), sp):
                cost -= w["pairing"] / 4 * v * 0.25
    s = ctx.staff[sid]
    if s.min_weekly_hours < WEEKLY_HOLIDAY_PAY_HOURS and s.employment != "사업주":
        hours = weekly_hours(ctx, assignments).get(sid, 0.0)
        if hours < WEEKLY_HOLIDAY_PAY_HOURS <= hours + added_hours:
            cost += w["holiday_pay_creep"] / 6 * 3
            why.append("주 15시간 넘김(주휴수당 발생)")
    return cost, why


def _score(
    ctx: Context,
    assignments: list[Assignment],
    sid: str,
    ds: str,
    need_senior: bool,
    shift_id: str = "",
    role: str = "",
):
    """작을수록 우선:
    1) 숙련자가 꼭 필요한 칸이 아니면, 최소시간을 이미 채운 숙련자는 뒤로 (숙련자 칸을 위해 아껴 둔다)
    2) 희망·계약 최소시간 대비 부족 비율이 큰 사람 (시간 보장, 0.1 단위)
    3) 운영 방침 점수: 같은 날 이어 붙이기 + 상한 대비 누적시간(공정성) + 선호·만족도·주말 공정성·궁합
    4) ID
    """
    s = ctx.staff[sid]
    hours = weekly_hours(ctx, assignments).get(sid, 0.0)
    deficit_ratio = (
        max(0.0, s.min_weekly_hours - hours) / s.min_weekly_hours if s.min_weekly_hours else 0.0
    )
    same_day = any(a["staff_id"] == sid and a["date"] == ds for a in assignments)
    keep_senior_free = 1 if (s.is_senior and not need_senior and deficit_ratio == 0) else 0
    fairness = hours / ctx.caps[sid] if ctx.caps[sid] else 1.0
    policy = (0 if same_day else 2) + fairness
    if shift_id:
        sh = ctx.shifts[shift_id]
        added = (sh["end_min"] - sh["start_min"]) / 60
        policy += soft_cost(ctx, assignments, sid, ds, shift_id, role, added)[0]
    return (keep_senior_free, -round(deficit_ratio, 1), round(policy, 3), sid)


def _fill_slot(ctx: Context, assignments: list[Assignment], need: dict[str, Any]) -> list[str]:
    ds, shift_id, role = need["date"], need["shift_id"], need["role"]
    d = D.parse_date(ds)
    notes = []
    while len(_slot(ctx, assignments, ds, shift_id, role)) < need["need"]:
        senior_short = _seniors(ctx, assignments, ds, shift_id, role) < need["senior_need"]
        closing_short = (
            need["closing_needs_senior"] and _seniors(ctx, assignments, ds, shift_id) == 0
        )
        need_senior = senior_short or closing_short
        candidates = [
            sid for sid in ctx.staff if not blockers(ctx, assignments, sid, d, shift_id, role)
        ]
        if not candidates:
            # 본래 역할로 못 채우면 겸직 가능한 직원(예: 카운터 가능한 주방 직원)
            candidates = [
                sid
                for sid in ctx.staff
                if role in ctx.staff[sid].secondary_roles
                and not blockers(ctx, assignments, sid, d, shift_id, role, allow_secondary=True)
            ]
        if need_senior:
            candidates = [sid for sid in candidates if ctx.staff[sid].is_senior] or candidates
        if not candidates and _release_for_cross_role(ctx, assignments, need):
            continue
        if not candidates:
            notes.append(f"{ds} {need['shift']} {role}: 배정 가능한 직원 없음")
            break
        best = min(
            candidates,
            key=lambda sid: _score(ctx, assignments, sid, ds, need_senior, shift_id, role),
        )
        assignments.append(_cell(ctx, ds, shift_id, best, role))
    return notes


def _release_for_cross_role(ctx: Context, assignments: list[Assignment], need: dict) -> bool:
    """겸직 가능한 직원 X가 같은 근무조의 본래 역할 칸에 있고, 그 칸을 다른 직원 Y가 대신 맡을 수
    있으면 Y를 X 자리에 넣고 X를 빈 역할 칸으로 옮긴다 (예: 주방 막내를 넣고 카운터 가능한 주방 직원을 홀로)."""
    ds, shift_id, role = need["date"], need["shift_id"], need["role"]
    d = D.parse_date(ds)
    movable = [
        a
        for a in assignments
        if a["date"] == ds
        and a["shift_id"] == shift_id
        and covers_shift(ctx, a)
        and a["role"] != role
        and role in ctx.staff[a["staff_id"]].secondary_roles
    ]
    best = None
    for x in movable:
        rest = [a for a in assignments if a is not x]
        x_cell = _cell(ctx, ds, shift_id, x["staff_id"], role)
        if blockers(ctx, rest, x["staff_id"], d, shift_id, role, allow_secondary=True):
            continue
        for y in ctx.staff:
            if y == x["staff_id"]:
                continue
            trial = rest + [x_cell]
            if blockers(ctx, trial, y, d, shift_id, x["role"]):
                continue
            after = trial + [_cell(ctx, ds, shift_id, y, x["role"])]
            if not _senior_ok_slot(ctx, after, ds, shift_id, x["role"]):
                continue
            score = (
                soft_cost(ctx, rest, x["staff_id"], ds, shift_id, role)[0]
                + soft_cost(ctx, trial, y, ds, shift_id, x["role"])[0]
            )
            if best is None or score < best[0]:
                best = (score, x, x_cell, y)
    if best is None:
        return False
    _, x, x_cell, y = best
    assignments.remove(x)
    assignments.append(x_cell)
    assignments.append(_cell(ctx, ds, shift_id, y, x["role"]))
    return True


def _senior_ok_slot(
    ctx: Context, assignments: list[Assignment], ds: str, shift_id: str, role: str
) -> bool:
    min_senior = int(ctx.constraints.get("min_senior_per_shift", {}).get(role, 0))
    if _seniors(ctx, assignments, ds, shift_id, role) < min_senior:
        return False
    closing = ctx.shifts[shift_id].get("closing") and "senior" in ctx.constraints.get(
        "closing_shift_requires", []
    )
    return not (closing and _seniors(ctx, assignments, ds, shift_id) == 0)


def _senior_ok(ctx: Context, assignments: list[Assignment], needs: list[dict], ds: str) -> bool:
    for n in needs:
        if n["date"] != ds:
            continue
        if _seniors(ctx, assignments, ds, n["shift_id"], n["role"]) < n["senior_need"]:
            return False
        if n["closing_needs_senior"] and _seniors(ctx, assignments, ds, n["shift_id"]) == 0:
            return False
    return True


# ---- 요청 반영 -----------------------------------------------------------------------------


def cover_candidates(
    ctx: Context, assignments: list[Assignment], blocks: list[Assignment], exclude: tuple = ()
) -> list[str]:
    """blocks 칸들을 대신 맡을 수 있는 직원 (교대·대타 후보)."""
    out = []
    for sid in ctx.staff:
        if sid in exclude:
            continue
        trial = list(assignments)
        ok = True
        for a in blocks:
            if blockers(ctx, trial, sid, D.parse_date(a["date"]), a["shift_id"], a["role"]):
                ok = False
                break
            trial.append({**a, "staff_id": sid})
        if ok:
            out.append(sid)
    return out


def _apply_swap(ctx: Context, assignments: list[Assignment], needs: list[dict], r: dict):
    a_id, b_id, ds = r["staff_id"], r["with_staff_id"], r["date"]
    d = D.parse_date(ds)
    a_blocks = [x for x in assignments if x["staff_id"] == a_id and x["date"] == ds]
    b_blocks = [x for x in assignments if x["staff_id"] == b_id and x["date"] == ds]
    if not a_blocks:
        return False, f"{a_id}는 {ds}에 근무가 없어 바꿀 근무가 없음", []
    same = {x["shift_id"] for x in a_blocks} & {x["shift_id"] for x in b_blocks}
    if same:
        names = ", ".join(ctx.shift_label(s) for s in sorted(same))
        return False, f"{b_id}도 이미 같은 근무조({names})라 맞바꿀 근무가 없음", []
    rest = [x for x in assignments if x not in a_blocks and x not in b_blocks]
    trial = list(rest)
    problems = []
    for x in a_blocks:
        why = blockers(ctx, trial, b_id, d, x["shift_id"], x["role"])
        if why:
            problems.append(
                f"{b_id}가 {ctx.shift_label(x['shift_id'])}에 못 들어감({', '.join(why)})"
            )
        trial.append({**x, "staff_id": b_id})
    for x in b_blocks:
        why = blockers(ctx, trial, a_id, d, x["shift_id"], x["role"])
        if why:
            problems.append(
                f"{a_id}가 {ctx.shift_label(x['shift_id'])}에 못 들어감({', '.join(why)})"
            )
        trial.append({**x, "staff_id": a_id})
    if not problems and not _senior_ok(ctx, trial, needs, ds):
        problems.append("바꾸면 숙련자 최소 인원(또는 마감조 숙련자 조건)을 못 채움")
    if problems:
        base = rest + b_blocks
        alts = [
            s
            for s in cover_candidates(ctx, base, a_blocks, exclude=(a_id, b_id))
            if _senior_ok(ctx, base + [{**x, "staff_id": s} for x in a_blocks], needs, ds)
        ]
        return False, "; ".join(problems), alts
    assignments[:] = trial
    return True, "", []


# ---- 계약시간 보충 · 호출 제안 ---------------------------------------------------------------


def _paid_hours(ctx: Context, assignments: list[Assignment], sid: str) -> float:
    return weekly_hours(ctx, assignments).get(sid, 0.0)


def _trim(
    ctx: Context, assignments: list[Assignment], cell: Assignment, target: float, keep_end: bool
) -> Assignment:
    """cell 을 넣었을 때 target 시간을 넘으면, target 을 채우는 가장 짧은 길이로 자른다.
    keep_end=True 면 끝을 고정하고 시작을 늦춘다(앞에 붙는 보충), 아니면 끝을 당긴다."""
    s0, e0 = span(ctx, cell)
    best = cell
    length = e0 - s0 - STEP_MIN
    while length >= STEP_MIN:
        sp = (e0 - length, e0) if keep_end else (s0, s0 + length)
        trial = _cell(ctx, cell["date"], cell["shift_id"], cell["staff_id"], cell["role"], sp)
        if _paid_hours(ctx, assignments + [trial], cell["staff_id"]) + 1e-9 < target:
            break
        best = trial
        length -= STEP_MIN
    return best


def _free_segments(
    ctx: Context, sid: str, d: date, shift_id: str, mine: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """근무조 구간(첫·마지막 근무조는 work_window 까지 늘림) ∩ 근무 가능 시간 − 이미 근무 중인 구간."""
    sh = ctx.shifts[shift_id]
    start = ctx.win_start if sh["start_min"] == ctx.op_start else sh["start_min"]
    end = ctx.win_end if sh["end_min"] == ctx.op_end else sh["end_min"]
    out = []
    for a, b in ctx.availability(sid, d):
        lo, hi = max(start, a), min(end, b)
        pieces = [(lo, hi)] if hi - lo >= STEP_MIN else []
        for m0, m1 in sorted(mine):
            nxt = []
            for p0, p1 in pieces:
                if m1 <= p0 or p1 <= m0:
                    nxt.append((p0, p1))
                    continue
                if m0 - p0 >= STEP_MIN:
                    nxt.append((p0, m0))
                if p1 - m1 >= STEP_MIN:
                    nxt.append((m1, p1))
            pieces = nxt
        out += pieces
    return out


def _top_up_contract_hours(
    ctx: Context, assignments: list[Assignment], needs: list[dict], only: set[str] | None = None
) -> list[dict[str, Any]]:
    """최소 계약시간에 못 미친 직원에게 보충 근무를 붙인다.

    - 같은 날 이어지는 시간을 먼저 붙이고(오픈 준비·마감 정리 포함), 없으면 새 날(최소 2시간)을 연다.
    - 근무 가능 시간이 근무조 일부만 겹치면 그 부분만 넣는다(예: 09:00~10:00).
    - 붙였을 때 계약시간을 넘으면 30분 단위로 잘라 정확히 맞춘다.
    - 붙일 시간대는 인원 대비 수요가 큰 곳 → 선호·공정성 점수 순.
    - 사업주는 맨 나중, 일용직(최소시간 0)은 대상 아님. 휴무·교대를 요청한 날은 건드리지 않는다.
    - only 가 있으면 그 직원만 (공지된 근무표를 고칠 때 시간이 줄어든 사람만 보충).
    """
    hands_off = {(r["staff_id"], r.get("date")) for r in ctx.requests if r.get("date")}
    need_of = {(n["date"], n["shift_id"], n["role"]): n["need"] for n in needs}
    order = sorted(
        (
            s
            for s in ctx.staff.values()
            if s.min_weekly_hours > 0 and (only is None or s.staff_id in only)
        ),
        key=lambda s: (
            s.employment == "사업주",
            s.employment != "정규",
            -(s.min_weekly_hours - _paid_hours(ctx, assignments, s.staff_id)),
            s.staff_id,
        ),
    )
    log = []
    for s in order:
        sid = s.staff_id
        target = min(s.min_weekly_hours, ctx.caps[sid])
        before = _paid_hours(ctx, assignments, sid)
        added: list[str] = []
        while _paid_hours(ctx, assignments, sid) + 1e-9 < target:
            options = []
            for d in ctx.days:
                ds = d.isoformat()
                if not ctx.is_open(d) or (sid, ds) in hands_off:
                    continue
                mine = [
                    span(ctx, a) for a in assignments if a["staff_id"] == sid and a["date"] == ds
                ]
                for shift_id in ctx.shifts:
                    for sp in _free_segments(ctx, sid, d, shift_id, mine):
                        if mine and not any(sp[1] == m[0] or sp[0] == m[1] for m in mine):
                            continue  # 쪼개진 출근은 만들지 않는다
                        if blockers(ctx, assignments, sid, d, shift_id, s.role, sp):
                            continue
                        have = len(_slot(ctx, assignments, ds, shift_id, s.role))
                        load = have / max(1, need_of.get((ds, shift_id, s.role), 0))
                        cost, _ = soft_cost(
                            ctx, assignments, sid, ds, shift_id, s.role, (sp[1] - sp[0]) / 60, sp
                        )
                        keep_end = bool(mine) and sp[1] == min(m[0] for m in mine)
                        rank = (0 if mine else 1, round(load, 2), round(cost, 3), ds, sp[0])
                        options.append((rank, ds, shift_id, sp, keep_end, bool(mine)))
            if not options:
                break
            _, ds, shift_id, full, keep_end, extends = min(options)
            cell = _trim(
                ctx, assignments, _cell(ctx, ds, shift_id, sid, s.role, full), target, keep_end
            )
            sp = span(ctx, cell)
            if not extends and sp[1] - sp[0] < MIN_EXTRA_DAY_MIN <= full[1] - full[0]:
                longer = (sp[0], sp[0] + MIN_EXTRA_DAY_MIN)
                if not blockers(ctx, assignments, sid, D.parse_date(ds), shift_id, s.role, longer):
                    cell = _cell(ctx, ds, shift_id, sid, s.role, longer)
            cell["purpose"] = "계약시간 보충"
            assignments.append(cell)
            a, b = span(ctx, cell)
            wd = D.weekday_name(D.parse_date(ds))
            added.append(f"{ds[5:]}({wd}) {D.to_hhmm(a)}-{D.to_hhmm(b)}")
        after = _paid_hours(ctx, assignments, sid)
        if added or after + 1e-9 < target:
            log.append(
                {
                    "staff_id": sid,
                    "name": s.name,
                    "min_weekly_hours": s.min_weekly_hours,
                    "before_hours": round(before, 2),
                    "after_hours": round(after, 2),
                    "added": added,
                    "met": after + 1e-9 >= target,
                    "reason": "" if after + 1e-9 >= target else _short_reason(ctx, sid),
                }
            )
    return log


def _short_reason(ctx: Context, sid: str) -> str:
    offs = [r["date"] for r in ctx.requests if r["type"] == "day_off" and r["staff_id"] == sid]
    if offs:
        days = ", ".join(x[5:] for x in sorted(offs))
        return f"휴무 {len(offs)}일({days})로 근무일이 줄어 계약시간을 다 못 채움"
    return "근무 가능 시간·연속근무 한도 안에서 더 붙일 시간이 없음"


def call_suggestions(
    ctx: Context, assignments: list[Assignment], needs: list[dict]
) -> list[dict[str, Any]]:
    """채우지 못한 칸마다 호출 제안: 일용직 호출(예상 비용) + 본인 동의 시 가능한 직원."""
    on_call = ctx.constraints.get("on_call", {})
    out = []
    for n in needs:
        ds, shift_id, role = n["date"], n["shift_id"], n["role"]
        gap = n["need"] - len(_slot(ctx, assignments, ds, shift_id, role))
        if gap <= 0:
            continue
        d = D.parse_date(ds)
        sh = ctx.shifts[shift_id]
        hours = (sh["end_min"] - sh["start_min"]) / 60
        cfg = on_call.get(role, {})
        wages = [s.hourly_wage for s in ctx.staff.values() if s.role == role and s.hourly_wage]
        wage = float(cfg.get("hourly_wage") or (min(wages) if wages else 0))
        ask = []
        for sid, st in ctx.staff.items():
            if not st.can_work(role):
                continue
            why = blockers(ctx, assignments, sid, d, shift_id, role, allow_secondary=True)
            if why and all(w == "근무 가능 시간 아님" for w in why):
                _, dislikes = soft_cost(ctx, assignments, sid, ds, shift_id, role)
                if not any(
                    "기피" in w for w in dislikes
                ):  # 오픈·주말 등을 '불가'로 적은 직원은 빼기
                    ask.append(f"{st.name}({sid})")
        out.append(
            {
                "date": ds,
                "weekday": D.weekday_name(d),
                "shift": ctx.shift_label(shift_id),
                "role": role,
                "gap": gap,
                "call": f"{cfg.get('label', role + ' 일용직')} {gap}명 호출 "
                f"({sh['start']}-{sh['end']}, {hours:g}시간)",
                "estimated_cost_krw": int(round(gap * hours * wage, -2)),
                "ask_if_agreed": ask,
            }
        )
    return out


def generate_draft(
    week_start: str,
    keep_existing: bool = True,
    demand_adjustment_pct: float = 0.0,
    as_of: str | None = None,
) -> dict[str, Any]:
    ctx = Context(week_start, as_of)
    needs = estimate_needs(ctx, demand_adjustment_pct)
    existing = D.load_schedule(week_start) if keep_existing else None
    before = [
        {k: a[k] for k in ("date", "shift_id", "staff_id", "role")}
        for a in (existing or {}).get("assignments", [])
    ]
    assignments = [dict(a) for a in before]
    reflected: list[str] = []
    unmet: list[dict[str, Any]] = []

    # 1) 휴무 요청·가능 시간 변경에 걸리는 기존 칸을 비운다
    removed_for: dict[str, list[Assignment]] = defaultdict(list)
    for a in list(assignments):
        d = D.parse_date(a["date"])
        if ctx.day_off(a["staff_id"], d) or not ctx.is_available(
            a["staff_id"], d, a["shift_id"], span(ctx, a)
        ):
            assignments.remove(a)
            removed_for[a["staff_id"]].append(a)

    # 2) 빈칸 채우기: 마감조·숙련자 조건이 있는 칸부터
    notes: list[str] = []
    order = sorted(
        needs,
        key=lambda n: (n["date"], not n["closing_needs_senior"], -n["senior_need"], n["shift_id"]),
    )
    for n in order:
        notes += _fill_slot(ctx, assignments, n)

    # 3) 휴무 요청: 빈자리를 못 채웠으면 휴무를 줄 수 없음 → 원래대로 되돌리고 대안 제시
    for r in [r for r in ctx.requests if r["type"] == "day_off"]:
        sid, ds = r["staff_id"], r["date"]
        role = ctx.staff[sid].role
        gap = any(
            n["date"] == ds
            and n["role"] == role
            and len(_slot(ctx, assignments, ds, n["shift_id"], role)) < n["need"]
            for n in needs
        )
        if gap and removed_for.get(sid) and not r.get("owner_approved"):
            back = [a for a in removed_for[sid] if a["date"] == ds]
            assignments.extend(back)
            alt_days = [
                d.isoformat()
                for d in ctx.days
                if d.isoformat() != ds
                and any(a["staff_id"] == sid and a["date"] == d.isoformat() for a in assignments)
                and cover_candidates(
                    ctx,
                    [
                        a
                        for a in assignments
                        if not (a["staff_id"] == sid and a["date"] == d.isoformat())
                    ],
                    [a for a in assignments if a["staff_id"] == sid and a["date"] == d.isoformat()],
                    exclude=(sid,),
                )
            ]
            unmet.append(
                {
                    "request_id": r["request_id"],
                    "staff_id": sid,
                    "type": "day_off",
                    "date": ds,
                    "reason": "대신 들어갈 직원이 없어 인원 공백이 생김",
                    "alternative_days": alt_days,
                }
            )
            notes = [x for x in notes if not x.startswith(ds)]
        else:
            reflected.append(r["request_id"])

    # 4) 교대 요청
    for r in [r for r in ctx.requests if r["type"] == "swap"]:
        if r.get("status") == "applied":
            reflected.append(r["request_id"])
            continue
        ok, why, alts = _apply_swap(ctx, assignments, needs, r)
        if ok:
            reflected.append(r["request_id"])
        else:
            unmet.append(
                {
                    "request_id": r["request_id"],
                    "staff_id": r["staff_id"],
                    "type": "swap",
                    "date": r["date"],
                    "with_staff_id": r["with_staff_id"],
                    "reason": why,
                    "alternative_staff": alts,
                }
            )

    reflected += [r["request_id"] for r in ctx.requests if r["type"] == "availability_change"]

    # 5) 계약시간 보충 → 6) 남은 공백은 호출 제안
    # 공지된 근무표를 고칠 때는 요청에 걸린 칸만 바꾼다(직원 혼란 최소화) → 보충은 새로 짤 때만.
    top_up = [] if existing else _top_up_contract_hours(ctx, assignments, needs)
    calls = call_suggestions(ctx, assignments, needs)

    assignments.sort(
        key=lambda a: (a["date"], ctx.shifts[a["shift_id"]]["start_min"], a["role"], a["staff_id"])
    )
    draft = {
        "draft_id": _next_draft_id(week_start),
        "week_start": week_start,
        "based_on_published_at": (existing or {}).get("published_at"),
        "keep_existing": keep_existing,
        "demand_adjustment_pct": demand_adjustment_pct,
        "as_of": as_of,
        "assignments": assignments,
        "reflected_requests": sorted(set(reflected)),
        "unmet_requests": unmet,
        "fill_notes": notes,
        "contract_top_up": top_up,
        "call_suggestions": calls,
        "cross_role": [
            f"{a['date']} {ctx.shift_label(a['shift_id'])} {ctx.staff[a['staff_id']].name}"
            f"({a['staff_id']}): {ctx.staff[a['staff_id']].role} → {a['role']} 겸직"
            for a in assignments
            if a.get("cross_role")
        ],
        "changes": _diff(before, assignments) if existing else [],
    }
    D.save_draft(draft)
    return draft


def _next_draft_id(week_start: str) -> str:
    n = 1
    while D.load_draft(f"D-{week_start}-{n:02d}"):
        n += 1
    return f"D-{week_start}-{n:02d}"


def _diff(before: list[Assignment], after: list[Assignment]) -> list[dict[str, Any]]:
    def key(a):
        return (a["date"], a["shift_id"], a["role"], a["staff_id"])

    b, c = {key(a) for a in before}, {key(a) for a in after}
    out = [
        dict(zip(("date", "shift_id", "role", "staff_id"), k, strict=True), change="빠짐")
        for k in b - c
    ]
    out += [
        dict(zip(("date", "shift_id", "role", "staff_id"), k, strict=True), change="들어감")
        for k in c - b
    ]
    return sorted(
        out, key=lambda x: (x["date"], x["shift_id"], x["change"] != "빠짐", x["staff_id"])
    )


# ---- 검사 ---------------------------------------------------------------------------------


def validate(schedule: dict[str, Any]) -> dict[str, Any]:
    ctx = Context(schedule["week_start"], schedule.get("as_of"))
    unmet_ids = {u["request_id"] for u in schedule.get("unmet_requests", [])}
    ctx.requests = [r for r in ctx.requests if r["request_id"] not in unmet_ids]
    assignments = schedule["assignments"]
    needs = estimate_needs(ctx, schedule.get("demand_adjustment_pct", 0.0))
    issues: list[dict[str, Any]] = []

    def add(severity: str, code: str, message: str, **kw: Any) -> None:
        issues.append({"severity": severity, "code": code, "message": message, **kw})

    for n in needs:
        got = len(_slot(ctx, assignments, n["date"], n["shift_id"], n["role"]))
        where = f"{n['date']}({n['weekday']}) {n['shift']} {n['role']}"
        if got < n["need"]:
            add(
                "warning",
                "coverage_gap",
                f"{where}: {n['need']}명 필요, {got}명 배정",
                date=n["date"],
                shift_id=n["shift_id"],
                role=n["role"],
            )
        if _seniors(ctx, assignments, n["date"], n["shift_id"], n["role"]) < n["senior_need"]:
            add(
                "warning",
                "senior_missing",
                f"{where}: 숙련자 {n['senior_need']}명 미만",
                date=n["date"],
            )
        if n["closing_needs_senior"] and _seniors(ctx, assignments, n["date"], n["shift_id"]) == 0:
            add(
                "warning",
                "closing_senior_missing",
                f"{where}: 마감조에 숙련자 없음",
                date=n["date"],
            )

    for a in assignments:
        sid, d, ds = a["staff_id"], D.parse_date(a["date"]), a["date"]
        s = ctx.staff.get(sid)
        if s is None:
            add("error", "unknown_staff", f"명단에 없는 직원 {sid}", date=ds)
            continue
        sp = span(ctx, a)
        label = f"{s.name}({sid}) {ds} {D.to_hhmm(sp[0])}-{D.to_hhmm(sp[1])}"
        if ctx.day_off(sid, d):
            add("error", "day_off_violation", f"{label}: 휴무 요청일에 배정", date=ds, staff_id=sid)
        if not ctx.is_available(sid, d, a["shift_id"], sp):
            add(
                "error",
                "availability_violation",
                f"{label}: 근무 가능 시간 밖",
                date=ds,
                staff_id=sid,
            )
        if s.is_minor and _minor_night(sp):
            add("error", "minor_night", f"{label}: 연소자 22시 이후 근무", date=ds, staff_id=sid)
        if a["role"] in s.secondary_roles:
            add(
                "info",
                "cross_role",
                f"{label}: {s.role} 담당이 {a['role']} 겸직",
                date=ds,
                staff_id=sid,
            )
        elif s.role != a["role"]:
            add(
                "warning",
                "role_mismatch",
                f"{label}: {s.role} 담당인데 {a['role']} 칸",
                date=ds,
                staff_id=sid,
            )
    for i, a in enumerate(assignments):
        for b in assignments[i + 1 :]:
            if (
                a["date"] == b["date"]
                and frozenset((a["staff_id"], b["staff_id"])) in ctx.do_not_pair
                and _overlaps(span(ctx, a), span(ctx, b))
            ):
                add(
                    "error",
                    "do_not_pair",
                    f"{a['date']} {a['staff_id']}·{b['staff_id']} 같은 시간대 배치 (관리자 제약)",
                    date=a["date"],
                )

    days = staff_days(ctx, [a for a in assignments if a["staff_id"] in ctx.staff])
    hours = weekly_hours(ctx, [a for a in assignments if a["staff_id"] in ctx.staff])
    for sid, s in ctx.staff.items():
        h = round(hours.get(sid, 0.0), 2)
        if h > ctx.caps[sid] + 1e-9:
            add(
                "error",
                "weekly_hours_exceeded",
                f"{s.name}({sid}) 주 {h:g}시간 > 상한 {ctx.caps[sid]:g}시간",
                staff_id=sid,
            )
        if s.min_weekly_hours and h < s.min_weekly_hours:
            add(
                "info",
                "below_min_hours",
                f"{s.name}({sid}) 주 {h:g}시간 < 희망·계약 {s.min_weekly_hours:g}시간",
                staff_id=sid,
            )
        if s.is_minor:
            for (who, ds), pieces in days.items():
                if who == sid and sum(p["paid_min"] for p in pieces) / 60 > MINOR_DAILY_MAX:
                    add(
                        "error",
                        "minor_daily",
                        f"{s.name}({sid}) {ds} 연소자 1일 7시간 초과",
                        date=ds,
                        staff_id=sid,
                    )
        worked = {a["date"] for a in assignments if a["staff_id"] == sid}
        if worked and _max_streak(ctx, sid, worked) > ctx.max_consecutive:
            add(
                "error",
                "consecutive_days",
                f"{s.name}({sid}) {ctx.max_consecutive + 1}일 이상 연속 근무 (주휴일 미보장)",
                staff_id=sid,
            )

    for u in schedule.get("unmet_requests", []):
        add(
            "warning",
            "unmet_request",
            f"{u['request_id']}({u['staff_id']} {u['type']} {u['date']}) 반영 못 함: {u['reason']}",
            staff_id=u["staff_id"],
        )

    cost = 0.0
    holiday_pay = []
    for sid, h in hours.items():
        wage = ctx.staff[sid].hourly_wage
        cost += h * wage
        if h >= WEEKLY_HOLIDAY_PAY_HOURS:
            holiday_pay.append(sid)
            cost += min(h, 40) / 40 * 8 * wage
    errors = sum(1 for i in issues if i["severity"] == "error")
    return {
        "week_start": schedule["week_start"],
        "ok": errors == 0,
        "error_count": errors,
        "warning_count": sum(1 for i in issues if i["severity"] == "warning"),
        "issues": issues,
        "weekly_hours": {sid: round(h, 2) for sid, h in sorted(hours.items())},
        "weekly_holiday_pay_staff": sorted(holiday_pay),
        "estimated_labor_cost_krw": int(round(cost, -2)),
        "call_suggestions": call_suggestions(ctx, assignments, needs),
        "note": "노동 기준은 근로기준법 일반 원칙입니다. 실제 계약·급여 판단은 노무사 확인이 필요합니다.",
    }


# ---- 보기 좋은 형태 ----------------------------------------------------------------------


def to_table(schedule: dict[str, Any]) -> list[dict[str, str]]:
    """날짜 × 근무조 표."""
    ctx = Context(schedule["week_start"])
    rows = []
    for d in ctx.days:
        ds, wd = d.isoformat(), D.weekday_name(d)
        if not ctx.is_open(d):
            rows.append({"date": ds, "weekday": wd, "shift": "휴무", "staff": ""})
            continue
        for shift_id in sorted(ctx.shifts, key=lambda k: ctx.shifts[k]["start_min"]):
            names = [
                _table_name(ctx, a)
                for a in schedule["assignments"]
                if a["date"] == ds and a["shift_id"] == shift_id and a["staff_id"] in ctx.staff
            ]
            rows.append(
                {
                    "date": ds,
                    "weekday": wd,
                    "shift": ctx.shift_label(shift_id),
                    "staff": ", ".join(names),
                }
            )
    return rows


def _table_name(ctx: Context, a: Assignment) -> str:
    s = ctx.staff[a["staff_id"]]
    tags = a["role"] + ("·숙련" if s.is_senior else "") + ("·겸직" if a.get("cross_role") else "")
    if a.get("start") or a.get("end"):
        sp = span(ctx, a)
        tags += f" {D.to_hhmm(sp[0])}-{D.to_hhmm(sp[1])} 보충"
    return f"{s.name}({tags})"


def per_staff(schedule: dict[str, Any]) -> dict[str, list[str]]:
    """직원별 근무 (공지문용). 이어지는 근무조는 합쳐서 표시."""
    ctx = Context(schedule["week_start"])
    out: dict[str, list[str]] = defaultdict(list)
    days = staff_days(ctx, [a for a in schedule["assignments"] if a["staff_id"] in ctx.staff])
    for (sid, ds), pieces in sorted(days.items()):
        wd = D.weekday_name(D.parse_date(ds))
        for p in pieces:
            brk = f" (휴게 {p['break']}분)" if p["break"] else ""
            out[f"{ctx.staff[sid].name}({sid})"].append(
                f"{ds[5:]}({wd}) {D.to_hhmm(p['start'])}-{D.to_hhmm(p['end'])}{brk}"
            )
    return dict(out)
