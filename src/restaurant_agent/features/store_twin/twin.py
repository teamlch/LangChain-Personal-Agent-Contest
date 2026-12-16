"""매장 트윈: 일손(근무표) → 시간대별로 받을 수 있는 주문 → 놓치는 매출 → 덜 쓰는 재료 → 발주.

기능 3(근무표)과 기능 1(발주)을 잇는 계산부. 모델 없이 결정적으로 계산한다.
기능 1 코드는 고치지 않고 공개 함수(build_recommendation, order_deadline, data_dir)만 부른다.

계산 순서
1. 그날 30분 칸마다 예상 수요 = 최근 4주 같은 요일 평균 (09_slot_staffing_outcome 의 주문수·메인메뉴,
   01_sales_menu_by_timeslot 의 메뉴별 수량) × (1 + 근무표 수요 예측 보정%)
2. 칸마다 일손 = 근무표에서 그 시간에 일하는 주방·홀 인원 (대타 반영 전/후 두 번)
3. 한 사람이 30분에 처리하는 양 = 지난 기록에서 바쁜 칸의 상위값(주방: 메인메뉴/주방 인원, 홀: 주문/홀 인원)
   - 보통 기준 90번째 백분위, 잘 버티는 기준 95번째 백분위 → 손실을 범위로 낸다
4. 처리 못 한 주문은 30분 기다려 주고(다음 칸에서 먼저 처리), 그래도 못 하면 놓친 것으로 본다
5. 놓친 비율 × 칸별 메뉴 수량 → 못 파는 메뉴 → 레시피(기능 1 recipes.csv) → 덜 쓰는 재료
6. 덜 쓰는 재료만큼 아직 주문할 수 있는 다음 납품분 추천을 줄인다 (기능 1 추천 공식을 그대로 쓰고
   납품일 재고에 '덜 쓴 양'을 더한 것과 같음)

데이터 폴더(STORE_TWIN_DATA_DIR, 기본 data/examples/282brunch):
  09_slot_staffing_outcome.csv   날짜·30분 칸별 주문수·메인메뉴·근무자
  01_sales_menu_by_timeslot.csv  날짜·30분 칸·메뉴별 판매수량
  02_menu_master.csv             메뉴 가격(현재가)
상태 폴더(STORE_TWIN_STATE_DIR, 기본 <기능 3 상태 폴더>/store_twin):
  applied.json                   이미 적용한 발주 조정 (같은 긴급 휴무를 두 번 적용하지 않음)
"""

from __future__ import annotations

import csv
import json
import math
import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from restaurant_agent.features.sales_ordering import tools as so
from restaurant_agent.features.shift_scheduler import data as D

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "examples" / "282brunch"

SLOT_MIN = 30
LOOKBACK_WEEKS = 4
CAPACITY_PCTL = {"보통": 0.90, "잘 버팀": 0.95}
"""한 사람이 30분에 처리하는 양: 지난 기록 상위 몇 % 값을 쓸지. 보통 기준으로 판단, 잘 버팀은 손실 하한."""
WAIT_SLOTS = 1
"""손님이 기다려 주는 칸 수 (30분). 그 뒤에도 못 받으면 놓친다."""
CALL_LEAD_HOURS = 2.0
"""빈 칸 시작까지 이 시간 이상 남아야 일용직 호출이 가능하다고 본다."""
MIN_IMPACT_KRW = 30_000
"""예상 매출 손실이 이보다 작으면 발주는 그대로 둔다 (포장 단위보다 작은 변화)."""
WEEKDAYS = "월화수목금토일"


def data_dir() -> Path:
    return Path(os.getenv("STORE_TWIN_DATA_DIR") or DEFAULT_DATA_DIR)


def state_dir() -> Path:
    env = os.getenv("STORE_TWIN_STATE_DIR")
    return Path(env) if env else D.state_dir() / "store_twin"


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _md(d: date) -> str:
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def _clean(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(x, 3)


def _pctl(values: list[float], q: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    return v[min(len(v) - 1, int(q * len(v)))]


# ---- 1. 시간대별 수요 ---------------------------------------------------------------


@lru_cache(maxsize=4)
def _slot_rows(path: str, mtime: float) -> tuple[dict[str, str], ...]:
    return tuple(_read(Path(path)))


@lru_cache(maxsize=4)
def _menu_rows(path: str, mtime: float) -> tuple[dict[str, str], ...]:
    return tuple(_read(Path(path)))


def _slot_outcomes() -> tuple[dict[str, str], ...]:
    p = data_dir() / "09_slot_staffing_outcome.csv"
    return _slot_rows(str(p), p.stat().st_mtime)


def _menu_slots() -> tuple[dict[str, str], ...]:
    p = data_dir() / "01_sales_menu_by_timeslot.csv"
    return _menu_rows(str(p), p.stat().st_mtime)


def has_data() -> bool:
    return all(
        (data_dir() / n).exists()
        for n in ("09_slot_staffing_outcome.csv", "01_sales_menu_by_timeslot.csv")
    )


def _to_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def slot_demand(day: date, known_before: date) -> dict[str, Any]:
    """day 의 30분 칸별 예상 수요. known_before 이전(그날 미포함) 기록 중 같은 요일 최근 4주 평균.

    결과: {"dates": [...], "adjustment_pct": x, "slots": {분: {"orders", "mains", "menus": {메뉴: 수량}}}}
    """
    rows = _slot_outcomes()
    same = sorted(
        {
            r["날짜"]
            for r in rows
            if r["날짜"] < known_before.isoformat()
            and date.fromisoformat(r["날짜"]).weekday() == day.weekday()
            and int(r["주문수"] or 0) > 0
        }
    )[-LOOKBACK_WEEKS:]
    if not same:
        return {"dates": [], "adjustment_pct": 0.0, "slots": {}}
    use = set(same)
    n = len(same)
    adj = D.load_forecast().get(day, {}).get("adjustment_pct", 0.0)
    factor = 1 + adj / 100
    slots: dict[int, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0.0, "mains": 0.0, "menus": defaultdict(float)}
    )
    for r in rows:
        if r["날짜"] in use:
            s = slots[_to_min(r["슬롯"])]
            s["orders"] += float(r["주문수"] or 0) / n * factor
            s["mains"] += float(r["메인메뉴"] or 0) / n * factor
    for r in _menu_slots():
        if r["날짜"] in use:
            slots[_to_min(r["슬롯"])]["menus"][r["메뉴"]] += float(r["판매수량"] or 0) / n * factor
    return {
        "dates": same,
        "adjustment_pct": adj,
        "slots": {k: {**v, "menus": dict(v["menus"])} for k, v in sorted(slots.items())},
    }


# ---- 2·3. 일손과 처리량 ---------------------------------------------------------------


def _roles() -> dict[str, str]:
    return {s.staff_id: s.role for s in D.load_staff()}


def capacity_per_person() -> dict[str, dict[str, float]]:
    """역할별 한 사람이 30분에 처리하는 양. 주방=메인메뉴, 홀=주문.

    지난 기록의 칸마다 (처리량 ÷ 그 칸에 근무한 그 역할 인원)을 구해, 손님이 있던 칸만 모아
    상위 백분위 값을 쓴다 (바쁠 때 실제로 해낸 양).
    """
    roles = _roles()
    per: dict[str, list[float]] = {"주방": [], "홀": []}
    for r in _slot_outcomes():
        workers = [w for w in (r["근무자"] or "").split(",") if w]
        k = sum(1 for w in workers if roles.get(w) == "주방")
        h = sum(1 for w in workers if roles.get(w) == "홀")
        mains, orders = float(r["메인메뉴"] or 0), float(r["주문수"] or 0)
        if k and mains:
            per["주방"].append(mains / k)
        if h and orders:
            per["홀"].append(orders / h)
    return {
        name: {role: round(_pctl(v, q), 2) for role, v in per.items()}
        for name, q in CAPACITY_PCTL.items()
    }


def staffing_by_slot(assignments: list[dict[str, Any]], day: date) -> dict[int, dict[str, int]]:
    """근무표 칸 → 30분 칸별 주방·홀 인원. 칸의 start/end(부분 근무)를 반영한다."""
    shifts = {s["id"]: s for s in D.load_constraints()["shifts"]}
    out: dict[int, dict[str, int]] = defaultdict(lambda: {"주방": 0, "홀": 0})
    for a in assignments:
        if a["date"] != day.isoformat():
            continue
        sh = shifts[a["shift_id"]]
        start = _to_min(a.get("start") or sh["start"])
        end = _to_min(a.get("end") or sh["end"])
        for m in range(start - start % SLOT_MIN, end, SLOT_MIN):
            out[m][a["role"]] += 1
    return out


# ---- 4. 시뮬레이션 -----------------------------------------------------------------


def _queue(demand: list[float], cap: list[float]) -> list[float]:
    """칸마다 수요·처리 가능량 → 칸마다 놓친 양(수요가 생긴 칸 기준). 기다린 손님을 먼저 받는다."""
    lost = [0.0] * len(demand)
    waiting: list[tuple[int, float]] = []  # (생긴 칸, 양)
    for t, (d, c) in enumerate(zip(demand, cap, strict=True)):
        left = c
        keep = []
        for origin, q in waiting:
            served = min(q, left)
            left -= served
            if q - served > 1e-9:
                if t - origin >= WAIT_SLOTS:
                    lost[origin] += q - served
                else:
                    keep.append((origin, q - served))
        served = min(d, left)
        if d - served > 1e-9:
            keep.append((t, d - served))
        waiting = keep
    for origin, q in waiting:  # 영업 끝까지 못 받은 손님
        lost[origin] += q
    return lost


def simulate(
    demand: dict[str, Any],
    staffing: dict[int, dict[str, int]],
    cap: dict[str, float],
) -> dict[int, float]:
    """칸별로 놓치는 비율(0~1). 주방(메인메뉴)과 홀(주문) 중 하나라도 막히면 그 손님은 못 받는다."""
    slots = sorted(demand["slots"])
    if not slots:
        return {}
    mains = [demand["slots"][m]["mains"] for m in slots]
    orders = [demand["slots"][m]["orders"] for m in slots]
    k_cap = [staffing.get(m, {}).get("주방", 0) * cap["주방"] for m in slots]
    # 홀 인원이 없는 칸(예: 주말 오픈조)은 주방 1명이 주문을 받는다고 본다
    h_cap = [
        max(
            staffing.get(m, {}).get("홀", 0),
            1 if staffing.get(m, {}).get("주방", 0) else 0,
        )
        * cap["홀"]
        for m in slots
    ]
    lost_k = _queue(mains, k_cap)
    lost_h = _queue(orders, h_cap)
    share = {}
    for i, m in enumerate(slots):
        sk = lost_k[i] / mains[i] if mains[i] > 0 else 0.0
        sh = lost_h[i] / orders[i] if orders[i] > 0 else 0.0
        share[m] = min(1.0, 1 - (1 - sk) * (1 - sh))
    return share


# ---- 5. 놓친 메뉴 → 돈·재료 -------------------------------------------------------------


def menu_prices() -> dict[str, float]:
    prices: dict[str, float] = {}
    path = data_dir() / "02_menu_master.csv"
    if path.exists():
        for r in _read(path):
            p = r.get("가격_2026_10_01부터") or r.get("가격_2026_09_30까지") or ""
            if p:
                prices[r["메뉴"]] = float(p)
    # 기능 1 매출 파일의 최근 단가로 빈 곳을 채운다 (음료 등)
    sales = so.data_dir() / "sales.csv"
    if sales.exists():
        for r in _read(sales):
            try:
                up = float(r.get("unit_price") or 0)
            except ValueError:
                continue
            if up > 0:
                prices.setdefault(r["menu"], up)
    return prices


def _recipes() -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = defaultdict(list)
    path = so.data_dir() / "recipes.csv"
    if path.exists():
        for r in _read(path):
            out[r["menu"]].append((r["item"], float(r["qty_per_menu"] or 0)))
    return out


def items_table() -> dict[str, dict[str, Any]]:
    """기능 1 items.csv 를 읽기만 한다 (거래처·포장 단위·단가·유통기한·배송 요일)."""
    path = so.data_dir() / "items.csv"
    out = {}
    if path.exists():
        for r in _read(path):
            out[r["item"]] = {
                "supplier": r["supplier"],
                "unit": r["unit"],
                "unit_price": float(r["unit_price"] or 0),
                "pack": float(r["pack_size"] or 1) or 1.0,
                "shelf": int(float(r["shelf_life_days"] or 0)),
                "delivery_days": {
                    WEEKDAYS.index(c) for c in r.get("delivery_days", "") if c in WEEKDAYS
                },
            }
    return out


def lost_menus(
    demand: dict[str, Any], before: dict[int, float], after: dict[int, float]
) -> dict[str, float]:
    """대타 반영 전(원래 근무표)보다 더 놓치는 메뉴 수량."""
    out: dict[str, float] = defaultdict(float)
    for m, slot in demand["slots"].items():
        extra = max(0.0, after.get(m, 0.0) - before.get(m, 0.0))
        if extra <= 0:
            continue
        for menu, q in slot["menus"].items():
            out[menu] += q * extra
    return {k: v for k, v in out.items() if v > 1e-6}


def ingredient_delta(menus: dict[str, float]) -> dict[str, float]:
    recipes = _recipes()
    out: dict[str, float] = defaultdict(float)
    for menu, q in menus.items():
        for item, per in recipes.get(menu, []):
            out[item] += q * per
    return dict(out)


# ---- 근무표 읽기 (기능 3 상태) ----------------------------------------------------------


def _key(a: dict[str, Any]) -> tuple[str, str, str, str]:
    return (a["date"], a["shift_id"], a["role"], a["staff_id"])


def schedules_for(staff_id: str, day: date) -> dict[str, Any]:
    """긴급 휴무 처리 기록 → 이 휴무 직전 근무표(original), 휴무 반영 후(after), 못 채운 칸(gaps).

    after = (대타 수정안이 있으면 수정안, 없으면 공지된 근무표)에서 그날 긴급 휴무로 빠진 직원
            모두(이번 직원 포함)의 칸을 뺀 것. 같은 날 여러 명이 빠져도 겹쳐서 반영된다.
    original = after 에 이번 직원의 원래 칸을 되돌리고 이번 대타 칸을 뺀 것 → 이번 휴무만의 영향을 잰다.
    """
    week = (day - timedelta(days=day.weekday())).isoformat()
    ds = day.isoformat()
    log = D.load_urgent_log()
    record = log.get(f"{staff_id}|{ds}")
    published = D.load_schedule(week)
    if not published:
        return {"status": "no_published_schedule", "week_start": week}
    draft = D.load_draft(record["draft_id"]) if record and record.get("draft_id") else None
    absent_today = {k.split("|")[0] for k in log if k.endswith(f"|{ds}")} | {staff_id}
    base = draft["assignments"] if draft else published["assignments"]
    after = [a for a in base if not (a["date"] == ds and a["staff_id"] in absent_today)]
    if draft:
        changes = draft.get("changes", [])
        added = {_key(c) for c in changes if c.get("change") == "들어감"}
        mine = [
            {k: c[k] for k in ("date", "shift_id", "role", "staff_id")}
            for c in changes
            if c.get("change") == "빠짐" and c["staff_id"] == staff_id
        ]
        original = [a for a in after if _key(a) not in added] + mine
    else:
        mine = [
            a for a in published["assignments"] if a["date"] == ds and a["staff_id"] == staff_id
        ]
        original = after + mine
    return {
        "status": "ok",
        "record": record,
        "original": original,
        "after": after,
        "gaps": (record or {}).get("gaps", []),
    }


# ---- 6. 발주 조정 ---------------------------------------------------------------------


# 발주로 못 줄여 남을 재료 중 이 금액 이상이고 한 포장의 10% 이상만 사장님께 알린다 (자잘한 것 제외)
CANNOT_CUT_ALERT_KRW = 1000


def _first_open_delivery(
    supplier: str, delivery_days: set[int], day: date, now: datetime, shelf: int
) -> tuple[date, str] | None:
    """덜 쓴 재료를 반영할 납품일: 아직 주문 마감 전인 납품 중 휴무일을 덮거나 그 뒤 첫 납품.

    돌려주는 how: "window"(그 납품분이 휴무일을 덮음 → 예상 소진이 준다),
                  "after"(휴무일 뒤 첫 납품 → 납품일 재고가 는다).
    """
    start = now.date()
    for k in range(0, 15):
        t = start + timedelta(days=k)
        if delivery_days and t.weekday() not in delivery_days:
            continue
        deadline = so.order_deadline(supplier, t)
        if deadline is None:
            deadline = datetime.combine(t - timedelta(days=1), datetime.max.time())
        if now > deadline:
            continue
        if t <= day:
            # t 납품분이 day 까지 버티는지: 다음 배송일이 day 이후면 덮는다
            nxt = next(
                (
                    t + timedelta(days=j)
                    for j in range(1, 15)
                    if not delivery_days or (t + timedelta(days=j)).weekday() in delivery_days
                ),
                t + timedelta(days=1),
            )
            if nxt > day:
                return t, "window"
            continue
        if shelf and (t - day).days >= shelf:
            return None  # 덜 쓴 재료가 다음 납품 전에 상한다 → 발주로는 못 줄임
        return t, "after"
    return None


def order_cuts(
    delta: dict[str, float],
    day: date,
    now: datetime,
    safety_stock_pct: float,
    max_waste_pct: float | None,
) -> dict[str, Any]:
    """덜 쓰는 재료(delta) → 거래처·납품일별 발주 줄이기 제안.

    기능 1 build_recommendation 의 같은 품목 줄(예상 소진·납품일 재고·여유분)을 그대로 쓰고,
    부족분에서 덜 쓰는 양만 빼서 포장 단위로 다시 올린다. 기능 1 추천보다 늘리는 일은 없다.
    """
    items = items_table()
    recs: dict[tuple[date, str | None], dict[str, Any]] = {}
    lines: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    existing: dict[tuple[str, date], dict[str, Any] | None] = {}
    for item, dq in sorted(
        delta.items(), key=lambda x: -x[1] * items.get(x[0], {}).get("unit_price", 0)
    ):
        info = items.get(item)
        if not info or dq <= 0:
            continue
        pick = _first_open_delivery(
            info["supplier"], info["delivery_days"], day, now, info["shelf"]
        )
        if pick is None:
            skipped.append(
                {
                    "item": item,
                    "supplier": info["supplier"],
                    "unit": info["unit"],
                    "less_usage": round(dq, 3),
                    "value_krw": round(dq * info["unit_price"]),
                    "reason": "주문 마감이 지났고 다음 납품 전에 상해서 발주로 줄일 수 없음",
                }
            )
            continue
        target, how = pick
        # 그 거래처·납품일에 이미 들어간 발주(승인한 발주서·실제 발주)가 있으면 새 발주서 대신 그 발주를 고친다
        key = (info["supplier"], target)
        if key not in existing:
            found = so.existing_orders(info["supplier"], target)
            existing[key] = found[0] if found else None
        prior = existing[key]
        rkey = (target, prior["order_id"] if prior else None)
        if rkey not in recs:
            recs[rkey] = so.build_recommendation(
                target,
                0.0,
                safety_stock_pct,
                max_waste_pct,
                now=now,
                exclude_order_id=prior["order_id"] if prior else None,
            )
        rec = recs[rkey]
        if rec.get("status") != "ok":
            skipped.append(
                {
                    "item": item,
                    "supplier": info["supplier"],
                    "unit": info["unit"],
                    "less_usage": round(dq, 3),
                    "value_krw": round(dq * info["unit_price"]),
                    "reason": rec.get("message", "추천 계산 실패"),
                }
            )
            continue
        line = next((r for r in rec["lines"] if r["item"] == item), None)
        if not line:
            continue
        pack = info["pack"]
        need, stock, buf = (
            float(line["forecast_usage"]),
            float(line["stock_at_delivery"]),
            float(line["buffer_pct"]),
        )
        if prior:
            # 이미 넣은 수량이 기준: 그보다 늘리지 않는다 (그 발주에 없는 품목은 건드리지 않음)
            base_qty = float(sum(float(i["qty"]) for i in prior["items"] if i["item"] == item))
            if not base_qty:
                continue
        else:
            base_qty = float(line["recommended_qty"])
        short = need * (1 + buf / 100) - stock - dq
        new_qty = math.ceil(short / pack - 1e-9) * pack if short > 0 else 0.0
        new_qty = min(base_qty, new_qty)
        lines.append(
            {
                "item": item,
                "supplier": info["supplier"],
                "unit": info["unit"],
                "delivery_date": target.isoformat(),
                "how": how,
                "correction_of": prior["order_id"] if prior else None,
                "less_usage": round(dq, 3),
                "less_usage_text": f"{_clean(round(dq, 2))} × {info['unit']}",
                "base_qty": _clean(base_qty),
                "new_qty": _clean(new_qty),
                "cut_qty": _clean(base_qty - new_qty),
                "saved_krw": round((base_qty - new_qty) * info["unit_price"]),
            }
        )
    changed = [x for x in lines if x["cut_qty"]]
    by_supplier: dict[str, dict[str, Any]] = {}
    for x in changed:
        s = by_supplier.setdefault(
            f"{x['supplier']}|{x['delivery_date']}",
            {
                "supplier": x["supplier"],
                "delivery_date": x["delivery_date"],
                "correction_of": x["correction_of"],
                "cuts": [],
                "saved_krw": 0,
            },
        )
        s["cuts"].append(x)
        s["saved_krw"] += x["saved_krw"]
    for s in by_supplier.values():
        target = date.fromisoformat(s["delivery_date"])
        cut = {c["item"]: c["new_qty"] for c in s["cuts"]}
        prior = existing.get((s["supplier"], target))
        rec = recs[(target, prior["order_id"] if prior else None)]
        s["order_by"] = rec["by_supplier"].get(s["supplier"], {}).get("order_by")
        if prior:
            # 이미 넣은 발주를 고친 수정안 (원래 발주 + 이번 조정)
            s["original_items"] = prior["items"]
            s["order_items"] = [
                {**i, "qty": cut.get(i["item"], i["qty"])}
                for i in prior["items"]
                if cut.get(i["item"], i["qty"])
            ]
            continue
        # 거래처별 완성 발주서(기능 1 추천 + 이번 조정): 승인되면 이대로 발주서를 만든다
        full = []
        for r in rec["lines"]:
            if r["supplier"] != s["supplier"] or not r["recommended_qty"]:
                continue
            qty = cut.get(r["item"], r["recommended_qty"])
            if qty:
                full.append({"item": r["item"], "qty": qty, "unit": r["unit"]})
        s["order_items"] = full
    return {
        "lines": lines,
        "changed": changed,
        "unchanged_count": len(lines) - len(changed),
        "skipped": skipped,
        # 사장님께 따로 알릴 것: 발주로 못 줄여 남을 재료 (아주 적은 양은 뺀다)
        "cannot_cut": [
            x
            for x in skipped
            if x.get("value_krw", 0) >= CANNOT_CUT_ALERT_KRW
            and x.get("less_usage", 0) >= 0.1 * items.get(x["item"], {}).get("pack", 1)
        ],
        "by_supplier": sorted(
            by_supplier.values(), key=lambda s: (s["delivery_date"], s["supplier"])
        ),
        "saved_krw": sum(x["saved_krw"] for x in changed),
    }


# ---- 전체: 긴급 휴무 → 발주 계획 ---------------------------------------------------------------


def _now(reported_at: str | None, day: date) -> datetime:
    if reported_at:
        return datetime.fromisoformat(reported_at).replace(tzinfo=None)
    return datetime.combine(day - timedelta(days=1), datetime.min.time()).replace(hour=15)


def stockout_averse(prefs: dict[str, Any], goal: str = "") -> bool:
    """사장님이 품절을 특히 싫어하는지 (프로필 위험 성향·목표에 '품절'이 있으면)."""
    return "품절" in f"{prefs.get('risk_tolerance', '')} {goal}"


def calls_allowed(prefs: dict[str, Any]) -> bool:
    """프로필 preferences.on_call_staff 가 '안 부름'·false 면 일용직 호출을 고려하지 않는다."""
    v = prefs.get("on_call_staff", True)
    if isinstance(v, str):
        return not any(w in v for w in ("안 부름", "안부름", "부르지", "없음", "false", "no"))
    return bool(v)


def _gap_cell(g: dict[str, Any], day: date) -> dict[str, Any] | None:
    """기능 3 gap('12/19(토) 10:00-13:00 주방') → 근무표 칸 모양 (호출했다고 치고 넣어 볼 때)."""
    try:
        times, role = g["cell"].split(" ")[1], g.get("role") or g["cell"].split(" ")[2]
        start, end = times.split("-")
    except (KeyError, IndexError, ValueError):
        return None
    return {
        "date": day.isoformat(),
        "shift_id": g.get("shift_id"),
        "role": role,
        "staff_id": "CALL",
        "start": start,
        "end": end,
    }


def _losses(
    demand: dict[str, Any],
    before: dict[int, dict[str, int]],
    after: dict[int, dict[str, int]],
    cap: dict[str, float],
    prices: dict[str, float],
    items: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    b, a = simulate(demand, before, cap), simulate(demand, after, cap)
    menus = lost_menus(demand, b, a)
    sales = sum(q * prices.get(m, 0) for m, q in menus.items())
    delta = ingredient_delta(menus)
    cost = sum(q * items.get(i, {}).get("unit_price", 0) for i, q in delta.items())
    return {
        "lost_share_by_slot": {
            _hhmm(m): round(a[m] - b.get(m, 0), 3) for m in a if a[m] - b.get(m, 0) > 0.005
        },
        "lost_menus": {m: round(q, 2) for m, q in sorted(menus.items(), key=lambda x: -x[1])},
        "lost_sales_krw": round(sales, -2),
        "ingredient_cost_krw": round(cost, -2),
        "lost_profit_krw": round(sales - cost, -2),
        "_delta": delta,
    }


def plan_absence_orders(
    staff_id: str,
    date_str: str,
    reported_at: str | None = None,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
    stockout_first: bool = False,
    allow_calls: bool = True,
) -> dict[str, Any]:
    """긴급 휴무(기능 3 처리 결과) → 그날 놓칠 매출 → 호출 vs 발주 줄이기 판단 → 발주 조정안.

    decision:
      no_change   대타로 인원이 그대로이거나 놓칠 매출이 작음 → 발주 그대로
      call        호출로 지킬 이익 > 호출 비용 → 호출 권장, 발주 그대로 (호출이 안 되면 order_plan 이 대안)
      cut_order   호출 비용 ≥ 지킬 이익, 호출 불가(시작 전 CALL_LEAD_HOURS 미만), 또는 사장님이 호출 안 함
                  → 놓칠 매출만큼 발주를 줄인다
    """
    day = D.parse_date(date_str)
    if not has_data():
        return {"status": "no_data", "message": f"시간대별 매출 데이터가 없습니다 ({data_dir()})"}
    sched = schedules_for(staff_id, day)
    if sched["status"] != "ok":
        return sched
    record = sched["record"]
    if record is None:
        return {
            "status": "not_handled",
            "message": f"{staff_id} {day} 긴급 휴무 처리 기록이 없습니다. "
            "먼저 기능 3 handle_urgent_absence 로 대타를 찾아야 합니다.",
        }
    reported_at = reported_at or record.get("reported_at")
    now = _now(reported_at, day)
    demand = slot_demand(day, known_before=min(day, now.date() + timedelta(days=1)))
    caps = capacity_per_person()
    st_before = staffing_by_slot(sched["original"], day)
    st_after = staffing_by_slot(sched["after"], day)
    prices, items = menu_prices(), items_table()

    # 호출할 수 있는 칸: 시작까지 CALL_LEAD_HOURS 이상 남은 칸 (사장님이 호출을 안 쓰면 없음)
    gaps = sched["gaps"]
    callable_gaps, late_gaps = [], []
    for g in gaps:
        cell = _gap_cell(g, day)
        start = (
            datetime.combine(day, datetime.min.time()) + timedelta(minutes=_to_min(cell["start"]))
            if cell
            else None
        )
        if (
            allow_calls
            and cell
            and start
            and (start - now).total_seconds() >= CALL_LEAD_HOURS * 3600
        ):
            callable_gaps.append((g, cell))
        else:
            late_gaps.append(g)
    call_cost = sum(int(g.get("estimated_cost_krw", 0)) for g, _ in callable_gaps)
    st_called = staffing_by_slot(sched["after"] + [c for _, c in callable_gaps], day)

    scenarios, with_call = {}, {}
    for name, cap in caps.items():
        scenarios[name] = {
            "capacity_per_person": cap,
            **_losses(demand, st_before, st_after, cap, prices, items),
        }
        with_call[name] = _losses(demand, st_before, st_called, cap, prices, items)
    main, light = scenarios["보통"], scenarios["잘 버팀"]
    call_saves = main["lost_profit_krw"] - with_call["보통"]["lost_profit_krw"]
    day_sales = sum(
        q * prices.get(m, 0) for s in demand["slots"].values() for m, q in s["menus"].items()
    )

    slot_table = []
    for m in sorted(demand["slots"]):
        dm = demand["slots"][m]
        if dm["orders"] < 0.05 and dm["mains"] < 0.05:
            continue
        b = st_before.get(m, {"주방": 0, "홀": 0})
        a = st_after.get(m, {"주방": 0, "홀": 0})
        slot_table.append(
            {
                "slot": _hhmm(m),
                "orders": round(dm["orders"], 1),
                "mains": round(dm["mains"], 1),
                "kitchen": f"{b['주방']}→{a['주방']}" if b["주방"] != a["주방"] else str(a["주방"]),
                "hall": f"{b['홀']}→{a['홀']}" if b["홀"] != a["홀"] else str(a["홀"]),
                "lost_pct": round(100 * main["lost_share_by_slot"].get(_hhmm(m), 0)),
            }
        )

    if not gaps:
        decision, why = "no_change", "대타로 인원이 그대로라 매출·발주 영향 없음 → 발주 그대로"
    elif main["lost_sales_krw"] < MIN_IMPACT_KRW:
        decision = "no_change"
        why = (
            f"빈 칸이 있어도 그 시간 손님이 적어 예상 매출 손실이 {main['lost_sales_krw']:,.0f}원 "
            f"(하루 예상 매출 {round(day_sales, -2):,.0f}원)으로 작음 → 발주 그대로"
        )
    elif callable_gaps and call_saves > call_cost:
        decision = "call"
        why = f"호출 비용 약 {call_cost:,}원 < 호출로 지킬 이익 약 {call_saves:,.0f}원 → 호출 권장, 발주 그대로"
    else:
        decision = "cut_order"
        if not allow_calls:
            why = "사장님 방침상 일용직을 부르지 않으므로 놓칠 매출만큼 발주를 줄입니다"
        elif not callable_gaps:
            why = f"빈 칸 시작까지 {CALL_LEAD_HOURS:g}시간이 안 남아 호출이 어렵습니다 → 놓칠 매출만큼 발주를 줄입니다"
        else:
            why = (
                f"호출 비용 약 {call_cost:,}원 ≥ 호출로 지킬 이익 약 {call_saves:,.0f}원 "
                "→ 호출보다 발주를 줄이는 쪽이 낫습니다"
            )

    basis = light if stockout_first else main
    plan = (
        order_cuts(basis["_delta"], day, now, safety_stock_pct, max_waste_pct)
        if decision != "no_change"
        else None
    )
    if plan is not None:
        # 그날 덜 쓸 재료 전부 (발주를 못 줄이는 품목 포함). 적용하면 기능 1 소진 보정으로 넘긴다
        plan["less_usage"] = {i: round(q, 3) for i, q in basis["_delta"].items() if q > 0}
    for x in (*scenarios.values(), *with_call.values()):
        x.pop("_delta")
    return {
        "status": "ok",
        "key": f"{staff_id}|{day.isoformat()}",
        "date": day.isoformat(),
        "date_text": _md(day),
        "staff_id": staff_id,
        "staff_name": record.get("name") or staff_id,
        "reported_at": reported_at,
        "shift_status": record.get("status"),
        "gaps": [
            {
                "cell": g["cell"],
                "call": g.get("call"),
                "estimated_cost_krw": g.get("estimated_cost_krw"),
                "callable": any(g is cg for cg, _ in callable_gaps),
            }
            for g in gaps
        ],
        "call_cost_krw": call_cost,
        "call_saves_profit_krw": round(call_saves, -2),
        "expected_day_sales_krw": round(day_sales, -2),
        "demand_basis": f"최근 {len(demand['dates'])}주 같은 요일({', '.join(demand['dates'])}) 평균"
        + (f", 수요 예측 {demand['adjustment_pct']:+g}%" if demand["adjustment_pct"] else ""),
        "slots": slot_table,
        "scenarios": scenarios,
        "lost_sales_range_krw": [light["lost_sales_krw"], main["lost_sales_krw"]],
        "decision": decision,
        "why": why,
        "order_basis": (
            "잘 버팀(손실 하한) 기준으로 적게 줄임 — 사장님이 품절 회피 우선"
            if stockout_first
            else "보통 기준"
        ),
        "order_plan": plan,
        "already_applied": load_applied().get(f"{staff_id}|{day.isoformat()}"),
    }


# ---- 적용 기록 ---------------------------------------------------------------------------


def load_applied() -> dict[str, Any]:
    path = state_dir() / "applied.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def record_applied(key: str, entry: dict[str, Any]) -> None:
    data = load_applied()
    data[key] = entry
    path = state_dir() / "applied.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
