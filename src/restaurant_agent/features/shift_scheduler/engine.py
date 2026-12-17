"""근무표 계산 엔진 (LLM 없이 결정적으로 동작).

- estimate_needs: 기본 필요 인원 + 수요 예측/이벤트 보정
- generate_draft: 요청(휴무·교대·가능시간 변경)과 관리자 제약을 반영해 주간 초안 작성
- validate: 인원 공백·숙련자·노동 기준·관리자 제약·미반영 요청 검사

배정 단위는 '근무조 칸'(날짜 × 근무조 × 역할)이다. 같은 직원이 같은 날 이어지는 두 근무조에
들어가면 한 번의 근무(예: 15:00~24:00)로 합쳐 휴게시간과 근로시간을 계산한다.

칸에는 start/end 를 따로 줄 수 있다(근무조 일부만 근무, 사장님이 직접 고친 칸 등).
필요 인원 충족 여부는 근무조 전체를 덮는 칸만 센다.

시간 기준: max_weekly_hours(계약 주당시간)는 넘지 않는 상한이다. min_weekly_hours 는 직원이 바라는
최소 시간으로, 배정 우선순위에만 쓰고 채우려고 근무를 더 붙이지 않는다.

배정 순서
1) 빈칸 채우기: 본래 역할 → 겸직 역할(secondary_roles) 순. 같은 조건이면 선호·공정성·궁합 점수로 고른다.
2) 휴무·교대 요청 반영
3) 그래도 남는 공백은 호출 제안(일용직·본인 동의 시 가능한 직원)으로 돌려준다.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from restaurant_agent.features.shift_scheduler import data as D

LEGAL_WEEKLY_MAX = 52.0  # 근로기준법 제50·53조: 주 40시간 + 연장 12시간
MINOR_WEEKLY_MAX = 35.0  # 제69조: 15세 이상 18세 미만 주 35시간
MINOR_DAILY_MAX = 7.0  # 제69조: 1일 7시간
MINOR_NIGHT_START, MINOR_NIGHT_END = 22 * 60, 6 * 60  # 제70조: 22:00~06:00 원칙적 금지
WEEKLY_HOLIDAY_PAY_HOURS = 15.0  # 주 15시간 이상이면 주휴수당 대상 (제55조, 제18조 제3항)
DEFAULT_MAX_CONSECUTIVE = 6  # 주 1회 유급휴일 → 7일 연속 근무 불가

# 운영 방침 가중치 기본값 (manager_constraints.json 의 policy_weights 로 덮어씀)
DEFAULT_WEIGHTS = {
    "preference": 3.0,  # 선호 오픈·마감·주말, 기피 포지션
    "weekend_fairness": 4.0,  # 최근 주말 근무가 많은 사람은 주말 칸에서 뒤로
    "consecutive_pref": 5.0,  # 본인이 원하는 최대 연속근무일 넘기지 않기
    "pairing": 4.0,  # 궁합 점수(+ 함께, - 떨어뜨리기)
    "holiday_pay_creep": 6.0,  # 희망 최소 15시간 미만 직원이 15시간을 넘지 않게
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


def _fill_slot(
    ctx: Context, assignments: list[Assignment], need: dict[str, Any], allow_cross: bool = False
) -> list[str]:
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
        if not candidates and allow_cross:
            # 본래 역할로 못 채우면 겸직 가능한 직원(예: 카운터 가능한 주방 직원)
            candidates = [
                sid
                for sid in ctx.staff
                if role in ctx.staff[sid].secondary_roles
                and not blockers(ctx, assignments, sid, d, shift_id, role, allow_secondary=True)
            ]
        if need_senior:
            candidates = [sid for sid in candidates if ctx.staff[sid].is_senior] or candidates
        if not candidates and allow_cross and _release_for_cross_role(ctx, assignments, need):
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


# ---- 호출 제안 ---------------------------------------------------------------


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


def check_event_staffing(
    date_str: str,
    delivery_pct: float = 0.0,
    dine_in_pct: float = 0.0,
    total_pct: float | None = None,
    draft_id: str | None = None,
) -> dict[str, Any]:
    """그날 손님 증감(동네 일정 등)을 반영한 필요 인원 vs 근무표 배정 (기능 2 → 기능 3 넘김용)."""
    d = D.parse_date(date_str)
    week = (d - timedelta(days=d.weekday())).isoformat()
    ctx = Context(week)
    ds = d.isoformat()
    if not ctx.is_open(d):
        return {
            "status": "closed",
            "date": ds,
            "message": "영업하지 않는 날이라 인원 점검이 필요 없습니다.",
        }
    kitchen = (delivery_pct + dine_in_pct) / 2 if total_pct is None else total_pct
    extra = {"주방": kitchen, "홀": dine_in_pct}
    rows = []
    for n in estimate_needs(ctx):
        if n["date"] != ds:
            continue
        add = extra.get(n["role"], kitchen)
        need = _round_half_up(n["base"] * (1 + (n["adjustment_pct"] + add) / 100))
        if n["base"] >= 1:
            need = max(1, need)
        rows.append(n | {"usual": n["need"], "need": need, "event_pct": round(add, 1)})
    schedule = D.load_draft(draft_id) if draft_id else D.load_schedule(week)
    base = {
        "date": ds,
        "weekday": D.weekday_name(d),
        "kitchen_pct": round(kitchen, 1),
        "hall_pct": round(dine_in_pct, 1),
    }
    if not schedule:
        return base | {
            "status": "no_schedule",
            "week_start": week,
            "needs": [
                {"shift": r["shift"], "role": r["role"], "usual": r["usual"], "need": r["need"]}
                for r in rows
            ],
            "message": "그 주 근무표가 아직 없습니다. 초안을 만들 때 이 날 인원을 위 need 기준으로 맞추세요.",
        }
    assignments = schedule["assignments"]
    table, shortages, surplus = [], [], []
    for r in rows:
        got = len(_slot(ctx, assignments, ds, r["shift_id"], r["role"]))
        item = {
            "shift": r["shift"],
            "role": r["role"],
            "usual": r["usual"],
            "need": r["need"],
            "assigned": got,
        }
        table.append(item)
        if got < r["need"]:
            # 원래 모자랐던 칸(평소 기준)과 이 일정 때문에 더 모자란 칸을 나눠 보여 준다
            shortages.append(
                item
                | {
                    "gap": r["need"] - got,
                    "already_short": max(0, r["usual"] - got),
                    "from_event": max(0, r["need"] - max(got, r["usual"])),
                }
            )
        elif got > r["need"] and r["need"] < r["usual"]:
            surplus.append(item | {"extra": got - r["need"]})
    status = "short" if shortages else "surplus" if surplus else "enough"
    return base | {
        "status": status,
        "week_start": week,
        "source": f"초안 {draft_id}" if draft_id else "공지된 근무표",
        "table": table,
        "shortages": shortages,
        "surplus": surplus,
        "call_suggestions": call_suggestions(ctx, assignments, rows) if shortages else [],
    }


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
        _fill_slot(ctx, assignments, n)
    # 겸직은 모든 칸을 본래 역할로 먼저 채운 뒤에만 (홀 직원을 주방으로 빼서 홀이 비는 일 방지)
    for n in order:
        notes += _fill_slot(ctx, assignments, n, allow_cross=True)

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

    # 5) 남은 공백은 호출 제안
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
        "created_at": datetime.now(UTC).isoformat(),
        "assignments": assignments,
        "reflected_requests": sorted(set(reflected)),
        "unmet_requests": unmet,
        "fill_notes": notes,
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
                f"{s.name}({sid}) 주 {h:g}시간 < 희망 최소 {s.min_weekly_hours:g}시간 (참고)",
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


# ---- 공지 뒤 긴급 휴무 (이슈 #9-2) ---------------------------------------------------------


def publish_blockers(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """공지를 막는 error. 긴급 휴무 수정안은 공지된 근무표에 원래 있던 error 는 빼고, 이번에 새로 생긴 것만."""
    errors = [i for i in validate(draft)["issues"] if i["severity"] == "error"]
    if draft.get("kind") != "urgent_absence":
        return errors
    base = D.load_schedule(draft["week_start"]) or {"assignments": []}
    before = validate({"week_start": draft["week_start"], "as_of": draft.get("as_of"), **base})[
        "issues"
    ]
    known = {i["message"] for i in before if i["severity"] == "error"}
    return [e for e in errors if e["message"] not in known]


def _cell_text(ctx: Context, a: Assignment) -> str:
    d = D.parse_date(a["date"])
    s, e = span(ctx, a)
    return f"{d.month}/{d.day}({D.weekday_name(d)}) {D.to_hhmm(s)}-{D.to_hhmm(e)} {a['role']}"


def _cells_text(ctx: Context, cells: list[Assignment]) -> str:
    """이어지는 칸은 합쳐서 '12/17(목) 10:00-15:00 홀' 처럼."""
    pieces: list[list[Any]] = []
    for a in sorted(cells, key=lambda a: (a["date"], span(ctx, a))):
        s, e = span(ctx, a)
        last = pieces[-1] if pieces else None
        if last and last[0] == a["date"] and last[3] == a["role"] and s <= last[2]:
            last[2] = max(last[2], e)
        else:
            pieces.append([a["date"], s, e, a["role"]])
    out = []
    for ds, s, e, role in pieces:
        d = D.parse_date(ds)
        out.append(f"{d.month}/{d.day}({D.weekday_name(d)}) {D.to_hhmm(s)}-{D.to_hhmm(e)} {role}")
    return ", ".join(out)


def _cover_options(
    ctx: Context, assignments: list[Assignment], cells: list[Assignment], exclude: tuple[str, ...]
) -> list[tuple[str, bool]]:
    """cells 를 모두 대신 맡을 수 있는 (직원, 겸직 여부). 본래 역할 후보가 없을 때만 겸직 후보."""
    plain = cover_candidates(ctx, assignments, cells, exclude=exclude)
    if plain:
        return [(sid, False) for sid in plain]
    out = []
    for sid, st in ctx.staff.items():
        if sid in exclude or not all(c["role"] in st.secondary_roles for c in cells):
            continue
        trial, ok = list(assignments), True
        for c in cells:
            d = D.parse_date(c["date"])
            if blockers(ctx, trial, sid, d, c["shift_id"], c["role"], allow_secondary=True):
                ok = False
                break
            trial.append({**c, "staff_id": sid, "cross_role": True})
        if ok:
            out.append((sid, True))
    return out


def _pick(ctx: Context, base: list[Assignment], options, cells, absent_senior: bool) -> str:
    ds, c0 = cells[0]["date"], cells[0]
    return min(
        options,
        key=lambda o: (
            0
            if (ctx.staff[o[0]].is_senior or not absent_senior)
            else 1,  # 숙련자 빈자리는 숙련자로
            o[1],  # 본래 역할 먼저
            _score(ctx, base, o[0], ds, absent_senior, c0["shift_id"], c0["role"]),
        ),
    )


def _is_day_worker(st: D.Staff) -> bool:
    """일용직(단기 인력). 사장님이 '일용직은 부르지 마'라고 하면 대타 후보에서 뺀다."""
    return st.employment.startswith("일용")


def _gap_options(
    ctx: Context,
    assignments: list[Assignment],
    cell: Assignment,
    absent: str,
    skip: tuple[str, ...] = (),
):
    """대타가 없는 칸: 호출 비용 + 본인 동의 시 가능한 직원 + 사장님이 직접 들어가는 안."""
    d = D.parse_date(cell["date"])
    s, e = span(ctx, cell)
    hours = (e - s) / 60
    role = cell["role"]
    cfg = ctx.constraints.get("on_call", {}).get(role, {})
    wages = [x.hourly_wage for x in ctx.staff.values() if x.role == role and x.hourly_wage]
    wage = float(cfg.get("hourly_wage") or (min(wages) if wages else 0))
    ask, owner = [], None
    for sid, st in ctx.staff.items():
        if sid == absent or sid in skip or not st.can_work(role):
            continue
        why = blockers(ctx, assignments, sid, d, cell["shift_id"], role, allow_secondary=True)
        if st.employment == "사업주":
            owner = {
                "staff_id": sid,
                "name": st.name,
                "possible": not why,
                "reasons": why,
            }
        elif why and all(w == "근무 가능 시간 아님" for w in why):
            ask.append(f"{st.name}({sid})")
    return {
        "cell": _cell_text(ctx, cell),
        "date": cell["date"],
        "shift_id": cell["shift_id"],
        "role": role,
        "call": f"{cfg.get('label', role + ' 일용직')} 1명 호출 "
        f"({D.to_hhmm(s)}-{D.to_hhmm(e)}, {hours:g}시간)",
        "estimated_cost_krw": int(round(hours * wage, -2)),
        "ask_if_agreed": ask,
        "owner_fill_in": owner,
    }


def plan_urgent_absence(
    staff_id: str,
    date_str: str,
    shift_id: str | None = None,
    reason: str = "",
    reported_at: str | None = None,
    avoid_day_workers: bool = False,
) -> dict[str, Any]:
    """공지된 근무표에서 staff_id 의 date 근무(또는 그 근무조)만 대타로 바꾸는 수정안.

    다른 칸은 건드리지 않는다. 대타가 1명이라도 있으면 초안(kind=urgent_absence)을 저장한다.
    같은 직원·같은 날짜는 한 번만 처리한다 (다시 오면 duplicate).
    avoid_day_workers: 사장님이 일용직(단기 인력)을 쓰지 말라고 했으면 대타 후보에서 뺀다.
    """
    d = D.parse_date(date_str)
    ds = d.isoformat()
    week = (d - timedelta(days=d.weekday())).isoformat()
    key = f"{staff_id}|{ds}"
    log = D.load_urgent_log()
    if key in log:
        return {"status": "duplicate", "key": key, "first": log[key]}
    published = D.load_schedule(week)
    if not published:
        return {"status": "no_published_schedule", "week_start": week}
    ctx = Context(week, reported_at)
    if staff_id not in ctx.staff:
        raise ValueError(f"직원 ID 없음: {staff_id}")
    if shift_id and shift_id not in ctx.shifts:
        raise ValueError(f"근무조 ID 없음: {shift_id} (가능: {', '.join(ctx.shifts)})")
    st = ctx.staff[staff_id]
    original = [dict(a) for a in published["assignments"]]
    cells = [
        a
        for a in original
        if a["staff_id"] == staff_id
        and a["date"] == ds
        and (not shift_id or a["shift_id"] == shift_id)
    ]
    cells.sort(key=lambda a: span(ctx, a))
    if not cells:
        return {
            "status": "not_scheduled",
            "week_start": week,
            "message": f"{st.name}({staff_id})는 {ds} 공지된 근무가 없습니다.",
        }
    base = [a for a in original if a not in cells]
    skip = tuple(sid for sid, s in ctx.staff.items() if avoid_day_workers and _is_day_worker(s))
    exclude = (staff_id, *skip)

    # 1) 한 사람이 전부 대신 → 2) 칸마다 따로
    plan: list[tuple[Assignment, str | None, bool]] = []
    options = _cover_options(ctx, base, cells, exclude)
    if options:
        sid, cross = _pick(ctx, base, options, cells, st.is_senior)
        plan = [(c, sid, cross) for c in cells]
    else:
        trial = list(base)
        for c in cells:
            opts = _cover_options(ctx, trial, [c], exclude)
            if opts:
                sid, cross = _pick(ctx, trial, opts, [c], st.is_senior)
                trial.append({**c, "staff_id": sid, **({"cross_role": True} if cross else {})})
                plan.append((c, sid, cross))
            else:
                plan.append((c, None, False))

    new = list(base)
    for c, sid, cross in plan:
        if sid:
            cell = {k: v for k, v in c.items() if k != "cross_role"} | {"staff_id": sid}
            new.append(cell | ({"cross_role": True} if cross else {}))
    gaps = [_gap_options(ctx, new, c, staff_id, skip) for c, sid, _ in plan if not sid]
    covers = [
        {
            "cell": _cell_text(ctx, c),
            "date": c["date"],
            "shift_id": c["shift_id"],
            "role": c["role"],
            "staff_id": sid,
            "name": ctx.staff[sid].name,
            "cross_role": cross,
            "day_worker": _is_day_worker(ctx.staff[sid]),
        }
        for c, sid, cross in plan
        if sid
    ]

    # 얼마나 급한가: 첫 근무 시작까지 남은 시간 (보고 시각 기준, 매장 현지 시각)
    first_start = span(ctx, cells[0])[0]
    start_dt = datetime.combine(d, datetime.min.time()) + timedelta(minutes=first_start)
    hours_left = None
    same_day = False
    if reported_at:
        rep = datetime.fromisoformat(reported_at).replace(tzinfo=None)
        hours_left = round((start_dt - rep).total_seconds() / 3600, 1)
        same_day = rep.date() == d

    # 직원에게 갈 문장 (사유는 쓰지 않는다: 개인 사정이 공개될 수 있음)
    head = "[오늘 근무 변경]" if same_day else "[근무 변경]"
    absent_cells = _cells_text(ctx, cells)
    by_cover: dict[str, list[Assignment]] = defaultdict(list)
    for c, sid, _ in plan:
        if sid:
            by_cover[sid].append(c)
    cover_requests = {
        f"{ctx.staff[sid].name}({sid})": f"{ctx.staff[sid].name}님, {_cells_text(ctx, c)} 근무에 "
        "급하게 빈자리가 생겼습니다. 대신 들어와 주실 수 있을까요?"
        for sid, c in by_cover.items()
    }
    notice_lines = [f"- {st.name}: {absent_cells} 근무 빠짐"] + [
        f"- {ctx.staff[sid].name}: {_cells_text(ctx, c)} 대타 근무" for sid, c in by_cover.items()
    ]

    result: dict[str, Any] = {
        "status": "covered" if not gaps else ("partially_covered" if covers else "no_cover"),
        "week_start": week,
        "absence": {
            "staff_id": staff_id,
            "name": st.name,
            "date": ds,
            "cells": [_cell_text(ctx, c) for c in cells],
            "reason_private": reason,
            "reported_at": reported_at,
            "hours_until_start": hours_left,
            "same_day": same_day,
        },
        "covers": covers,
        "gaps": gaps,
        "cover_requests": cover_requests,
        "notify_only": [st.name] + [ctx.staff[sid].name for sid in by_cover],
    }
    if covers:
        new.sort(
            key=lambda a: (
                a["date"],
                ctx.shifts[a["shift_id"]]["start_min"],
                a["role"],
                a["staff_id"],
            )
        )
        draft = {
            "draft_id": _next_draft_id(week),
            "kind": "urgent_absence",
            "week_start": week,
            "based_on_published_at": published.get("published_at"),
            "keep_existing": True,
            "demand_adjustment_pct": 0.0,
            "as_of": reported_at,
            "created_at": datetime.now(UTC).isoformat(),
            "assignments": new,
            "reflected_requests": [],
            "unmet_requests": [],
            "fill_notes": [],
            "call_suggestions": [
                {
                    "date": g["date"],
                    "shift": g["cell"],
                    "role": g["role"],
                    "gap": 1,
                    "call": g["call"],
                    "estimated_cost_krw": g["estimated_cost_krw"],
                }
                for g in gaps
            ],
            "cross_role": [
                f"{c['cell']} {c['name']}({c['staff_id']}) 겸직" for c in covers if c["cross_role"]
            ],
            "changes": _diff(original, new),
            "urgent": {
                "key": key,
                "head": head,
                "notice_lines": notice_lines,
                "notify_only": result["notify_only"],
            },
        }
        D.save_draft(draft)
        result["draft_id"] = draft["draft_id"]
        result["changes_from_published"] = draft["changes"]
    D.record_urgent(
        key,
        {
            "status": result["status"],
            "draft_id": result.get("draft_id"),
            "reported_at": reported_at,
            "handled_at": datetime.now().isoformat(timespec="seconds"),
            # 매장 트윈(store_twin)이 '못 채운 칸 → 놓칠 매출 → 발주'를 계산할 때 읽는다
            "name": st.name,
            "gaps": gaps,
        },
    )
    return result


def cancel_urgent_absence(
    staff_id: str, date_str: str, reported_at: str | None = None
) -> dict[str, Any]:
    """긴급 휴무 취소(직원이 결국 나올 수 있음). 처리 기록을 cancelled 로 바꾼다.

    - 대타 수정안을 아직 공지하지 않았으면(대타 없음 포함) 공지된 근무표가 그대로이므로 원래대로(restored).
    - 대타를 이미 공지했으면 근무표는 그대로 두고(cover_kept) 사장님이 판단하게 보고만 한다
      (대타에게 이미 알렸기 때문에 다시 바꾸면 직원 혼란).
    같은 취소가 다시 오면 duplicate. 처리 기록이 없으면 not_found.
    """
    d = D.parse_date(date_str)
    key = f"{staff_id}|{d.isoformat()}"
    record = D.load_urgent_log().get(key)
    if not record:
        return {
            "status": "not_found",
            "key": key,
            "message": f"{key} 긴급 휴무 처리 기록이 없습니다.",
        }
    if record.get("status") == "cancelled":
        return {"status": "duplicate", "key": key, "first": record}
    week = (d - timedelta(days=d.weekday())).isoformat()
    published = D.load_schedule(week) or {}
    cover_published = bool(
        record.get("draft_id") and published.get("source_draft_id") == record["draft_id"]
    )
    outcome = "cover_kept" if cover_published else "restored"
    D.record_urgent(
        key,
        {
            "status": "cancelled",
            "status_before_cancel": record.get("status"),
            "cancel_outcome": outcome,
            "cancel_reported_at": reported_at,
            "cancelled_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    name = record.get("name") or staff_id
    return {
        "status": outcome,
        "key": key,
        "name": name,
        "date": d.isoformat(),
        "message": (
            f"{name} {d.month}/{d.day} 근무는 원래 근무표대로입니다 (대타 공지 전이라 바꿀 칸 없음)."
            if outcome == "restored"
            else f"{name} {d.month}/{d.day} 칸은 이미 대타가 공지됐습니다. 근무표는 그대로 두고, "
            "원래 직원을 다시 넣을지는 사장님이 정합니다."
        ),
    }
