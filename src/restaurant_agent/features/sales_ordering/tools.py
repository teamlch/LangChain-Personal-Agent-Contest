"""기능 1 도구: 매출·발주 이력 분석 → 발주 추천 → 발주 실수 확인.

계산은 모두 결정적(deterministic)이라 모델 없이 테스트할 수 있다.
LLM 은 도구 결과를 읽고 사장님에게 보여줄 발주표/확인 사항으로 정리하는 역할만 한다.

모듈 (아래로 갈수록 위 모듈을 쓴다. 거꾸로 부르지 않는다)
  policy.py     조정값: 여유분·경고 기준·실험 스위치 (시뮬레이션·테스트가 바꿔 끼우는 곳)
  data.py       CSV 읽기·캐시, 날짜·숫자·단위 해석, 품목·거래처·매출·재고
  orders.py     발주 기록 = CSV 이력 + 발주 장부 + 소진 보정
  forecast.py   매출 × 레시피 → 품목별 하루 사용량, 요일별 예측
  recommend.py  납품일 재고(유통기한 반영), build_recommendation, 거래처 배송일
  checks.py     넣은 발주의 실수 검사 (find_order_mistakes)
  drafts.py     발주서 파일·번호
  tools.py      (이 파일) 에이전트 도구, 다른 기능이 부르는 계산, 예전 이름 재노출
"""

from __future__ import annotations

import functools
import statistics
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from langchain_core.tools import tool

from restaurant_agent.core.wording import amount as _amt  # 수량+단위 ('160판(30구)')
from restaurant_agent.core.wording import josa as _josa  # 받침에 맞는 조사
from restaurant_agent.features.sales_ordering import policy as P
from restaurant_agent.features.sales_ordering.checks import _guess_delivery, find_order_mistakes
from restaurant_agent.features.sales_ordering.data import (
    _LEDGER_LOCK,
    WEEKDAYS,
    ItemInfo,
    _clean,
    _d,
    _dt,
    _inventory,
    _items,
    _num,
    _sales,
    data_warnings,
    ledger_path,
    order_deadline,
)
from restaurant_agent.features.sales_ordering.drafts import _day_text, _write_order_file
from restaurant_agent.features.sales_ordering.forecast import _check_range, _daily_usage, _day_need
from restaurant_agent.features.sales_ordering.orders import (
    CALENDAR_KEY_PREFIX,
    UsageChange,
    _orders,
    _recorded_adjustments,
    _truncate_ledger,
    existing_orders,
    record_order,
    record_usage_adjustment,
    replace_drafts,
)
from restaurant_agent.features.sales_ordering.recommend import (
    _covering_delivery,
    _undeliverable,
    build_recommendation,
)


def _tool_errors_as_result(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """도구 안의 입력 오류를 예외 대신 결과로 돌려준다.

    LangGraph ToolNode 기본값은 일반 예외를 다시 던져 이벤트 처리 전체가 멈춘다.
    잘못된 날짜 같은 입력 실수는 LLM 이 보고 고쳐 부를 수 있게 error 결과로 바꾼다.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            out = fn(*args, **kwargs)
        except (ValueError, KeyError, IndexError, TypeError, ArithmeticError) as e:
            out = {"status": "error", "message": f"{type(e).__name__}: {e}"}
        warnings = data_warnings()
        if warnings and isinstance(out, dict):
            out["data_warnings"] = warnings[:10] + (
                [f"외 {len(warnings) - 10}건"] if len(warnings) > 10 else []
            )
        return out

    return wrapper


# ---- 다른 기능이 부르는 계산 (매장 트윈 → plan_usage_change, 동네 일정 → plan_demand_change) ----
# 매장 트윈 테스트가 tools._first_changeable_delivery 를 바꿔 끼우므로, 이 묶음은 tools 에 둔다.


def _first_changeable_delivery(info: ItemInfo, day: date, now: datetime) -> date | None:
    """그날(day) 덜 쓰는 양을 반영할 납품일: 아직 주문 마감 전인 납품 중 day 를 덮거나 그 뒤 첫 납품.

    None: 마감이 지났고, 다음 납품 전에 남은 재료가 상한다 (발주로는 못 줄임).
    """
    as_of = _inventory()[0]
    for k in range(0, 15):
        t = now.date() + timedelta(days=k)
        if as_of is not None and t <= as_of:
            continue
        if _undeliverable(info.supplier, t) or (
            info.delivery_days and t.weekday() not in info.delivery_days
        ):
            continue
        deadline = order_deadline(info.supplier, t)
        if deadline is None:
            deadline = datetime.combine(t - timedelta(days=1), datetime.max.time())
        if now > deadline:
            continue
        if t <= day:
            if t + timedelta(days=info.cover_days(t)) > day:
                return t  # 이 납품분이 day 까지 버틴다 → 예상 소진이 준다
            continue
        if info.shelf_life_days and (t - day).days >= info.shelf_life_days:
            return None
        return t  # day 뒤 첫 납품 → 납품일 재고가 는다
    return None


def plan_usage_change(
    key: str,
    day: str | date,
    less_usage: dict[str, float],
    reason: str,
    now: datetime,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
) -> dict[str, Any]:
    """'그날 이 재료를 덜 쓴다'가 발주를 어떻게 바꿔야 하는지 (기록·실행은 하지 않는 미리보기).

    다른 기능(예: 매장 트윈의 직원 결근)이 줄일 발주를 직접 계산하지 않고 이걸 부른다.
    매출 마감 추천과 같은 계산(build_recommendation + 소진 보정)을 쓰므로, 줄인 뒤 다음 추천이
    다시 채우거나 더 줄이는 일이 없다.

    품목마다 아직 주문 마감 전인 첫 납품분(그날을 덮거나 그 뒤)을 고르고,
    - 그 거래처·납품일에 이미 넣은 발주가 있으면: 그 발주를 기준으로 줄인 수정안 (correction_of)
    - 없으면: 보정 반영 추천으로 만든 새 발주서 (기존 추천보다 줄어든 품목이 있을 때만)
    - 마감이 지났고 다음 납품 전에 상하면: cannot_cut (사장님께 알릴 것)
    적용할 때는 record_usage_adjustment(key, …) 로 같은 보정을 기록한다.
    """
    day = _d(day) if isinstance(day, str) else day
    less = {str(k): float(v) for k, v in less_usage.items() if float(v) > 0}
    change: UsageChange = (str(key), day, less, reason)
    items = _items()
    recs: dict[tuple[date, str | None, bool], dict[str, Any]] = {}

    def rec(target: date, exclude: str | None, adjusted: bool) -> dict[str, Any]:
        k = (target, exclude, adjusted)
        if k not in recs:
            recs[k] = build_recommendation(
                target,
                0.0,
                safety_stock_pct,
                max_waste_pct,
                exclude_order_id=exclude,
                now=now,
                usage_adjustments=True,
                extra_usage=change if adjusted else None,
            )
        return recs[k]

    def qty_in(r: dict[str, Any], item: str) -> float | None:
        if r.get("status") != "ok":
            return None
        return next((float(x["recommended_qty"]) for x in r["lines"] if x["item"] == item), None)

    lines: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    existing: dict[tuple[str, date], dict[str, Any] | None] = {}
    for item, dq in sorted(
        less.items(), key=lambda x: -x[1] * getattr(items.get(x[0]), "unit_price", 0)
    ):
        info = items.get(item)
        if info is None:
            continue
        target = _first_changeable_delivery(info, day, now)
        if target is None:
            skipped.append(
                {
                    "item": item,
                    "supplier": info.supplier,
                    "unit": info.unit,
                    "less_usage": round(dq, 3),
                    "value_krw": round(dq * info.unit_price),
                    "reason": "주문 마감이 지났고 다음 납품 전에 상해서 발주로 줄일 수 없음",
                }
            )
            continue
        if (info.supplier, target) not in existing:
            found = existing_orders(info.supplier, target)
            existing[(info.supplier, target)] = found[0] if found else None
        prior = existing[(info.supplier, target)]
        if prior:
            # 이미 넣은 수량이 기준: 그 발주를 빼고 보정 반영해 다시 계산한 수량까지 줄인다
            base = sum(float(i["qty"]) for i in prior["items"] if i["item"] == item)
            if not base:
                continue  # 그 발주에 없는 품목은 건드리지 않는다
            new = qty_in(rec(target, prior["order_id"], True), item)
        else:
            base = qty_in(rec(target, None, False), item) or 0.0
            new = qty_in(rec(target, None, True), item)
        if new is None:
            continue
        new = min(base, new)
        lines.append(
            {
                "item": item,
                "supplier": info.supplier,
                "unit": info.unit,
                "delivery_date": target.isoformat(),
                "how": "window" if target <= day else "after",
                "correction_of": prior["order_id"] if prior else None,
                "less_usage": round(dq, 3),
                "base_qty": _clean(base),
                "new_qty": _clean(new),
                "cut_qty": _clean(base - new),
                "saved_krw": round((base - new) * info.unit_price),
            }
        )
    changed = [x for x in lines if x["cut_qty"]]
    by_supplier: dict[tuple[str, str], dict[str, Any]] = {}
    for x in changed:
        g = by_supplier.setdefault(
            (x["supplier"], x["delivery_date"]),
            {
                "supplier": x["supplier"],
                "delivery_date": x["delivery_date"],
                "correction_of": x["correction_of"],
                "cuts": [],
                "saved_krw": 0,
            },
        )
        g["cuts"].append(x)
        g["saved_krw"] += x["saved_krw"]
    for g in by_supplier.values():
        target = _d(g["delivery_date"])
        cut = {c["item"]: c["new_qty"] for c in g["cuts"]}
        prior = existing.get((g["supplier"], target))
        full = rec(target, prior["order_id"] if prior else None, True)
        g["order_by"] = full["by_supplier"].get(g["supplier"], {}).get("order_by")
        if prior:
            g["original_items"] = prior["items"]
            g["order_items"] = [
                {**i, "qty": cut.get(i["item"], i["qty"])}
                for i in prior["items"]
                if cut.get(i["item"], i["qty"])
            ]
        else:
            # 그 거래처 납품분 전체 발주서 (보정 반영 추천 그대로)
            g["order_items"] = [
                {"item": r["item"], "qty": r["recommended_qty"], "unit": r["unit"]}
                for r in full["lines"]
                if r["supplier"] == g["supplier"] and r["recommended_qty"]
            ]
    return {
        "lines": lines,
        "changed": changed,
        "unchanged_count": len(lines) - len(changed),
        "skipped": skipped,
        "cannot_cut": [
            x
            for x in skipped
            if x["value_krw"] >= P.CANNOT_CUT_ALERT_KRW
            and x["less_usage"] >= 0.1 * items[x["item"]].pack_size
        ],
        "by_supplier": sorted(
            by_supplier.values(), key=lambda g: (g["delivery_date"], g["supplier"])
        ),
        "saved_krw": sum(x["saved_krw"] for x in changed),
        "less_usage": {k: round(v, 3) for k, v in less.items()},
    }


def plan_demand_change(
    key: str,
    day: str | date,
    demand_adjustment_pct: float,
    reason: str,
    now: datetime,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
) -> dict[str, Any]:
    """하루짜리 수요 변화(동네 일정 등)가 발주를 어떻게 바꿔야 하는지 (기록·실행 없는 미리보기).

    매출 증감 %를 '그날 하루' 품목별 소진 변화(그날 예상 소진 × %)로 바꿔 소진 보정으로 계산한다.
    recommend_order 에 % 를 넣으면 그 납품분이 버티는 여러 날 모두에 % 가 붙고(과발주),
    그날이 배송 요일이 아닌 품목은 빠지기 때문이다.

    품목마다 그날을 책임지는 납품분을 골라
    - 늘어남: 이미 넣은 발주가 있으면 늘어난 만큼만 추가 발주서(add_orders), 없으면 마감 때 반영(at_close),
      그 납품분 주문 마감이 지났으면 late
    - 줄어듦: 이미 넣은 발주가 있으면 줄어든 만큼 뺀 수정안(corrections), 없으면 마감 때 반영(at_close)
    같은 key 로 이미 기록된 값(같은 일정의 이전 값·취소)은 이 값으로 바꿔 친다.
    적용할 때는 record_usage_adjustment(key, day, change_less_usage, reason) 로 기록한다.
    """
    day = _d(day) if isinstance(day, str) else day
    items = _items()
    usage = _daily_usage()
    more: dict[str, float] = {}
    if demand_adjustment_pct:
        for item in items:
            q = _day_need(item, day, usage)["qty"] * demand_adjustment_pct / 100
            if abs(q) > 1e-9:
                more[item] = q
    less = {k: -v for k, v in more.items()}
    change: UsageChange = (str(key), day, less, reason)

    # 같은 key 의 이전 기록 (일정 날짜·값이 바뀌었거나 취소됐으면 그 품목도 다시 본다)
    old = _recorded_adjustments().get(str(key))
    old_more: dict[tuple[date, str], float] = {}
    if old:
        try:
            old_day = _d(old["day"])
            for k, v in (old.get("less_usage") or {}).items():
                old_more[(old_day, str(k))] = -float(v)
        except (KeyError, ValueError, TypeError):
            old_more = {}
    net: dict[tuple[date, str], float] = defaultdict(float)
    for item, q in more.items():
        net[(day, item)] += q
    for k, q in old_more.items():
        net[k] -= q

    recs: dict[tuple[date, str | None, bool], dict[str, Any]] = {}

    def rec(target: date, exclude: str | None, adjusted: bool) -> dict[str, Any]:
        k = (target, exclude, adjusted)
        if k not in recs:
            recs[k] = build_recommendation(
                target,
                0.0,
                safety_stock_pct,
                max_waste_pct,
                exclude_order_id=exclude,
                now=now,
                usage_adjustments=True,
                extra_usage=change if adjusted else None,
            )
        return recs[k]

    def qty_in(r: dict[str, Any], item: str) -> float:
        if r.get("status") != "ok":
            return 0.0
        return next((float(x["recommended_qty"]) for x in r["lines"] if x["item"] == item), 0.0)

    groups: dict[tuple[str, date], list[str]] = defaultdict(list)
    late: list[dict[str, Any]] = []
    for (d, item), q in sorted(net.items(), key=lambda x: (x[0][0], x[0][1])):
        info = items.get(item)
        if info is None or abs(q) < 1e-9:
            continue
        if q > 0:
            target, is_late = _covering_delivery(info, d, now)
        else:
            target = _first_changeable_delivery(info, d, now)
            is_late = target is None
        if target is None or is_late:
            late.append(
                {
                    "item": item,
                    "supplier": info.supplier,
                    "unit": info.unit,
                    "day": d.isoformat(),
                    "delivery_date": target.isoformat() if target else None,
                    "change_usage": round(q, 3),
                    "reason": "주문 마감이 지나 이 납품분은 바꿀 수 없음",
                }
            )
            continue
        if item not in groups[(info.supplier, target)]:
            groups[(info.supplier, target)].append(item)

    add_orders, corrections, at_close = [], [], []
    for (supplier, target), names in sorted(groups.items(), key=lambda x: (x[0][1], x[0][0])):
        found = existing_orders(supplier, target)
        prior = found[0] if found else None
        order_by = rec(target, None, False).get("by_supplier", {}).get(supplier, {}).get("order_by")
        head = {"supplier": supplier, "delivery_date": target.isoformat(), "order_by": order_by}
        add, close_lines, fix = [], [], {}
        for item in names:
            info = items[item]
            usual, event = (
                qty_in(rec(target, None, False), item),
                qty_in(rec(target, None, True), item),
            )
            if prior and event > usual:
                add.append({"item": item, "qty": _clean(event - usual), "unit": info.unit})
            elif prior and event < usual:
                pass  # 이미 넣은 발주가 있으면 아래 수정안으로 (발주를 빼고 다시 계산)
            elif not prior and event != usual:
                close_lines.append(
                    {
                        "item": item,
                        "unit": info.unit,
                        "usual_qty": _clean(usual),
                        "event_qty": _clean(event),
                    }
                )
            if prior and event <= usual:
                placed = sum(float(i["qty"]) for i in prior["items"] if i["item"] == item)
                drop = qty_in(rec(target, prior["order_id"], False), item) - qty_in(
                    rec(target, prior["order_id"], True), item
                )
                if placed and drop > 0:
                    fix[item] = _clean(max(0.0, placed - drop))
        if add:
            cost = sum(float(a["qty"]) * items[a["item"]].unit_price for a in add)
            add_orders.append({**head, "items": add, "est_cost": round(cost)})
        if fix:
            proposed = [
                {**i, "qty": fix.get(i["item"], i["qty"])}
                for i in prior["items"]
                if fix.get(i["item"], i["qty"])
            ]
            corrections.append(
                {
                    **head,
                    "correction_of": prior["order_id"],
                    "original_items": prior["items"],
                    "proposed_items": proposed,
                    "changes": [
                        {
                            "item": i["item"],
                            "from": i["qty"],
                            "to": fix[i["item"]],
                            "unit": i.get("unit", ""),
                        }
                        for i in prior["items"]
                        if i["item"] in fix
                    ],
                }
            )
        if close_lines:
            at_close.append({**head, "lines": close_lines})
    return {
        "status": "ok",
        "key": str(key),
        "date": day.isoformat(),
        "demand_adjustment_pct": demand_adjustment_pct,
        "add_orders": add_orders,
        "corrections": corrections,
        "at_close": at_close,
        "late": late,
        "unchanged": not (add_orders or corrections or at_close or late),
        "change_less_usage": {k: round(v, 4) for k, v in less.items()},
    }


# ---- 읽기 도구 ----------------------------------------------------------------


@tool
@_tool_errors_as_result
def load_sales_history(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD, 최대 62일) 동안의 일별 매출 합계와 메뉴별 판매 수량을 조회한다."""
    start, end = _check_range(start_date, end_date)
    days: dict[date, dict[str, Any]] = {}
    for s in _sales():
        if start <= s["date"] <= end:
            d = days.setdefault(
                s["date"],
                {
                    "date": s["date"].isoformat(),
                    "weekday": WEEKDAYS[s["date"].weekday()],
                    "total_sales": 0,
                    "menus": {},
                },
            )
            d["total_sales"] += round(s["amount"])
            d["menus"][s["menu"]] = _clean(s["qty"])
    out = [days[k] for k in sorted(days)]
    return {
        "period": [start.isoformat(), end.isoformat()],
        "days": out,
        "period_total_sales": sum(d["total_sales"] for d in out),
    }


@tool
@_tool_errors_as_result
def load_order_history(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD, 최대 62일, 발주일 기준) 동안의 발주 내역을 조회한다.

    한 줄 = 발주 품목 1개 (order_id, 발주일, 납품일, 거래처, 품목, 수량, 단위, 단가).
    """
    start, end = _check_range(start_date, end_date)
    rows = [
        {
            **o,
            "order_date": o["order_date"].isoformat(),
            "delivery_date": o["delivery_date"].isoformat(),
            "qty": _clean(o["qty"]),
            "unit_price": _clean(o["unit_price"]),
        }
        for o in _orders()
        if start <= o["order_date"] <= end
    ]
    return {"period": [start.isoformat(), end.isoformat()], "orders": rows}


@tool
@_tool_errors_as_result
def analyze_consumption(item: str | None = None, days: int = 28) -> dict[str, Any]:
    """최근 days 일 동안 식자재 품목별 소진량을 분석한다 (매출 × 메뉴 레시피로 환산).

    품목별: 하루 평균, 요일별 중앙값, 최근 7일 vs 그 전 7일 추세(%), 가장 많이 쓴 날,
    현재 재고와 그 재고로 버틸 수 있는 일수. item 을 주면 그 품목만.
    """
    if days < 1:
        return {"status": "error", "message": "days 는 1 이상이어야 합니다."}
    usage = _daily_usage()
    if not usage:
        return {"status": "error", "message": "매출 또는 레시피 데이터가 없습니다."}
    as_of, stock = _inventory()
    items = _items()
    last = max(usage)
    window = sorted(d for d in usage if d > last - timedelta(days=days))
    names = sorted({i for d in window for i in usage[d]})
    if item is not None:
        if item not in names:
            return {
                "status": "error",
                "message": f"{item} 소진 기록이 없습니다.",
                "known_items": names,
            }
        names = [item]

    result = []
    for name in names:
        series = {d: usage[d].get(name, 0.0) for d in window}
        by_wd: dict[int, list[float]] = defaultdict(list)
        for d, q in series.items():
            by_wd[d.weekday()].append(q)
        last7 = sum(q for d, q in series.items() if d > last - timedelta(days=7))
        prev7 = sum(
            q
            for d, q in series.items()
            if last - timedelta(days=14) < d <= last - timedelta(days=7)
        )
        avg = sum(series.values()) / len(series)
        peak = max(series, key=series.get)
        on_hand = stock.get(name)
        unit = items[name].unit if name in items else ""
        result.append(
            {
                "item": name,
                "unit": unit,
                "daily_avg": _clean(avg),
                "weekday_median": {
                    WEEKDAYS[w]: _clean(statistics.median(v)) for w, v in sorted(by_wd.items())
                },
                "trend_7d_pct": round((last7 - prev7) / prev7 * 100, 1) if prev7 else None,
                "peak_day": {
                    "date": peak.isoformat(),
                    "weekday": WEEKDAYS[peak.weekday()],
                    "qty": _clean(series[peak]),
                },
                "on_hand": _clean(on_hand) if on_hand is not None else None,
                "days_of_cover": round(on_hand / avg, 1) if on_hand is not None and avg else None,
            }
        )
    return {
        "status": "ok",
        "period": [window[0].isoformat(), window[-1].isoformat()],
        "stock_as_of": as_of.isoformat() if as_of else None,
        "items": result,
    }


@tool
@_tool_errors_as_result
def recommend_order(
    target_date: str,
    demand_adjustment_pct: float = 0.0,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """target_date(YYYY-MM-DD) 납품분 발주 추천을 품목별·거래처별로 만든다.

    수량 = (발주 주기 동안 예상 소진량 × (1+수요보정) × (1+여유분)) − 납품일 예상 재고, 포장 단위로 올림.
    예상 소진량은 최근 4주 같은 요일 중앙값. 이미 넣어 둔 발주(납품 예정분)는 재고로 친다.

    demand_adjustment_pct: 이벤트 등으로 예상되는 수요 증감(%). 기능 2(event_scout) 결과를 반영할 때 사용.
    safety_stock_pct: 품절 대비 여유분(%). 사장님 프로필의 위험 성향에서 정한 값을 쓴다.
    max_waste_pct: 유통기한이 짧은 품목의 여유분 상한(%). 사장님 프로필의 폐기 한도.
    now: 지금 시각 (이벤트 occurred_at, ISO). 주면 주문 마감이 지난 거래처에 late 가 붙는다.
    결과의 deadlines 는 거래처별 주문 마감 시각 (빠른 순). 사장님께 '언제까지 주문' 을 알려줄 때 쓴다.
    """
    out = build_recommendation(
        _d(target_date),
        demand_adjustment_pct,
        safety_stock_pct,
        max_waste_pct,
        now=_dt(now) if now else None,
        usage_adjustments=True,
    )
    if demand_adjustment_pct and out.get("status") == "ok":
        same_day = [
            r.get("reason") or k
            for k, r in _recorded_adjustments().items()
            if k.startswith(CALENDAR_KEY_PREFIX)
            and r.get("day") == _d(target_date).isoformat()
            and r.get("less_usage")
        ]
        if same_day:
            # 그날 동네 일정은 reflect_demand_change 로 품목별로 이미 반영됨 → % 를 또 곱하면 두 번 반영
            out = build_recommendation(
                _d(target_date),
                0.0,
                safety_stock_pct,
                max_waste_pct,
                now=_dt(now) if now else None,
                usage_adjustments=True,
            )
            out["calendar_note"] = (
                f"동네 일정({', '.join(same_day)})은 그날 품목별로 이미 반영돼 있어 "
                f"수요 보정 {demand_adjustment_pct:+g}% 는 쓰지 않았습니다 (두 번 반영 방지)"
            )
    return out


@tool
@_tool_errors_as_result
def reflect_demand_change(
    date: str,
    demand_adjustment_pct: float,
    event_title: str,
    calendar_event_id: str = "",
    status: str = "",
    now: str = "",
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
) -> dict[str, Any]:
    """사장님이 승인한 동네 일정의 수요 변화(그날 매출 증감 %)를 발주에 반영한다 (sales_ordering.demand_change).

    그날 하루 품목별 소진 변화로 기록해, 다음 매출 마감 추천·발주 검사가 자동으로 같은 양을 반영한다.
    같은 일정(calendar_event_id)을 다시 넘기면 마지막 값이 이긴다. status='cancelled' 면 0% (원래대로).
    결과
    - add_orders: 이미 발주한 납품분에 더 필요한 양 → 그대로 submit_order_draft (추가 발주서, 승인 필요)
    - corrections: 이미 발주한 납품분을 줄일 수정안 → 그대로 request_order_correction (승인 필요)
    - at_close: 아직 발주 전 → 그 납품분 매출 마감 추천에 자동 반영 (품목별 평소→일정 반영 수량)
    - late: 주문 마감이 지나 바꿀 수 없는 품목
    date: 일정 날짜(YYYY-MM-DD, 그날 매출이 바뀌는 날). now: 이벤트 occurred_at (ISO).
    """
    pct = 0.0 if status == "cancelled" else float(demand_adjustment_pct)
    at = _dt(now) if now else datetime.now()
    day = _d(date)
    as_of = _inventory()[0]
    if day < at.date() or (as_of is not None and day <= as_of):
        return {
            "status": "skipped",
            "message": f"{date} 은(는) 이미 지난 날짜라 발주에 반영하지 않습니다.",
        }
    key = f"{CALENDAR_KEY_PREFIX}{calendar_event_id or event_title}"
    reason = str(event_title or "동네 일정")
    plan = plan_demand_change(key, day, pct, reason, at, safety_stock_pct, max_waste_pct)
    record_usage_adjustment(key, day, plan["change_less_usage"], reason)
    plan["recorded"] = True
    return plan


@tool
@_tool_errors_as_result
def check_order_mistakes(
    order_id: str,
    supplier: str,
    items: list[dict[str, Any]],
    delivery_date: str | None = None,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
    ordered_at: str | None = None,
    correction_of: str | None = None,
) -> dict[str, Any]:
    """방금 입력된 발주를 과거 발주 패턴·추천치와 비교해 실수 의심 항목을 찾는다.

    items: [{"item": "닭(10호)", "qty": 70, "unit": "마리", "unit_price": 6500(선택)}, ...]
    delivery_date: 납품일(YYYY-MM-DD). 생략하면 발주번호의 날짜 + 1일.
    safety_stock_pct, max_waste_pct: 추천치 비교용. recommend_order 와 같은 값을 쓴다.
    ordered_at: 발주를 넣은 시각 (이벤트 occurred_at, ISO). 주면 거래처 주문 마감이 지났는지 본다.
    correction_of: 정정 발주면 원래 발주번호 (payload 의 correction_of). 같은 번호 경고를 하지 않는다.

    확인 항목:
    - 매출 기반: 납품일 재고 + 발주량이 예상 소진량보다 적음(order_too_small, 품절 예상일),
      유통기한 안에 못 써서 폐기 예상 또는 주기 소진량의 2배 이상(order_too_large)
    - 평소의 3배 이상/1/3 이하 수량(단위 착오), 추천치와 큰 차이, 단위 불일치,
      평소 함께 넣던 품목 누락, 같은 납품일 중복 발주, 이미 등록된 발주번호, 단가 15% 이상 변동.
    - 거래처가 배송하지 않는 요일·매장 휴무일 납품(not_delivery_day, store_closed)
      → proposed_delivery_date 에 받을 수 있는 가장 빠른 날.
    문제가 없으면 status 가 "문제 없음".
    수량을 고치거나 품목을 더하거나 납품일을 바꿀 제안이 있으면 proposed_items 가 채워진다 →
    request_order_correction 으로 사장님께 확인 요청을 보낸다.
    검사한 발주는 발주 장부에 남아 다음 판단(같은 납품일 중복, 납품일 재고)에 쓰인다.
    """
    when = _dt(ordered_at) if ordered_at else None
    delivery = _d(delivery_date) if delivery_date else _guess_delivery(order_id)[0]
    # 같은 거래처·납품일의 승인 발주서는 이 발주로 대신한다 (둘을 함께 세지 않게)
    # 검사가 실패하면 대신한 발주서를 되살리려고, 지우기 전 장부 길이를 기억해 둔다
    # 발주서 지우기 → 검사 → (실패면 되돌림 / 성공이면 이 발주 기록) 을 장부 잠금 안에서 한 번에.
    # 그 사이 다른 실행이 장부에 쓰면, 되돌릴 때 그 기록까지 잘려 나가기 때문이다.
    with _LEDGER_LOCK:
        ledger = ledger_path()
        size = ledger.stat().st_size if ledger.exists() else 0
        try:
            replaced = replace_drafts(supplier, delivery, order_id) if delivery else {}
            result = find_order_mistakes(
                order_id,
                supplier,
                items,
                _d(delivery_date) if delivery_date else None,
                safety_stock_pct,
                max_waste_pct,
                when,
                correction_of,
                replaced,
            )
        except Exception:
            _truncate_ledger(size)
            raise
        if result.get("status") == "error":
            _truncate_ledger(size)  # 검사 실패: 발주서를 지운 기록을 되돌린다
            replaced = {}
        if replaced:
            result["replaced_draft"] = sorted(replaced)
        if result.get("status") != "error" and result.get("delivery_date"):
            record_order(order_id, supplier, result["delivery_date"], items, "placed", when)
    return result


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


@tool
@_tool_errors_as_result
def submit_order_draft(
    supplier: str,
    items: list[dict[str, Any]],
    delivery_date: str = "",
    memo: str = "",
    note_to_owner: str = "",
) -> dict[str, Any]:
    """거래처에 보낼 발주서를 확정한다. 실행 전 사장님 승인이 필요하다.

    items: [{"item": "닭(10호)", "qty": 40, "unit": "마리"}, ...]
    memo: 거래처에 전할 말 (발주서에 들어감). 없으면 비운다.
    note_to_owner: 사장님만 볼 참고 (최소 주문액 미달 안내 등). 승인 알림에만 보이고 발주서에는 안 들어감.
    지금은 실제 전송 대신 runs/order_drafts/ 에 발주서 파일을 만든다.
    승인된 발주서는 발주 장부에 남아 다음 추천·검사에서 '이미 넣은 발주'로 친다.
    """
    path, total, warnings = _write_order_file(
        f"# 발주서 — {supplier}", supplier, items, delivery_date, memo
    )
    order_id = f"DRAFT-{path.stem.split('_')[0]}"
    record_order(order_id, supplier, delivery_date, items, "draft")
    return {
        "status": "drafted",
        "order_id": order_id,
        "warnings": warnings,
        "sent": False,
        "supplier": supplier,
        "delivery_date": delivery_date,
        "total_est_cost": round(total),
        "file": str(path),
        "message": "발주서 파일을 만들었습니다 (거래처 전송 연동 전).",
    }


@tool
@_tool_errors_as_result
def request_order_correction(
    order_id: str,
    supplier: str,
    original_items: list[dict[str, Any]],
    proposed_items: list[dict[str, Any]],
    reasons: list[str],
    delivery_date: str = "",
    original_delivery_date: str = "",
) -> dict[str, Any]:
    """잘못 넣은 것으로 보이는 발주(너무 적거나 많음, 품목 누락)에 대해 사장님께 수정안을 보내 확인받는다.

    실행 전에 사장님 승인 단계가 있다.
    - 승인: proposed_items 로 고친 발주서를 만든다 (기존 발주를 대체).
    - 수정(edit): 사장님이 고친 수량으로 같은 일을 한다.
    - 거절: 사장님이 원래 발주가 맞다고 확인한 것이다. 원래 발주를 유지하고 다시 묻지 않는다.

    original_items: 사장님이 입력한 발주 그대로. proposed_items: check_order_mistakes 의 proposed_items.
    reasons: 사장님이 읽을 한 줄 사유들 (예: "닭 400마리: 유통기한 2일 동안 약 260마리 폐기 예상").
    delivery_date: 수정 후 납품일 (check_order_mistakes 의 proposed_delivery_date 가 있으면 그 값).
    original_delivery_date: 원래 발주의 납품일 (이벤트 payload). 납품일을 바꾸면 꼭 넘긴다.
    """
    if not str(delivery_date).strip():
        # 납품일을 안 넘기면 원래 납품일 그대로 (없으면 장부에서 찾음): 빈 값이면 장부에 안 남는다
        delivery_date = str(original_delivery_date or "").strip()
        if not delivery_date:
            found = [o["delivery_date"] for o in _orders() if o["order_id"] == order_id]
            delivery_date = found[-1].isoformat() if found else ""
    before = {str(i.get("item")): i.get("qty") for i in original_items}
    after = {str(i.get("item")): i.get("qty") for i in proposed_items}
    changes = []
    for name in list(before) + [n for n in after if n not in before]:
        b, a = before.get(name), after.get(name)
        if _num(b) != _num(a):
            changes.append(
                {"item": name, "from": b if b is not None else 0, "to": a if a is not None else 0}
            )
    # 발주서에는 거래처가 알아야 할 것만 (사유는 사장님용이라 넣지 않는다)
    master = _items()
    units = {str(i.get("item")): i.get("unit") for i in [*original_items, *proposed_items]}

    def amt(name: str, q: Any) -> str:
        unit = units.get(name) or (master[name].unit if name in master else "")
        return _amt(_num(q), unit)

    memo_lines = [f"원 발주 {_josa(order_id, '을')} 아래와 같이 고칩니다."]
    moved = original_delivery_date and str(original_delivery_date)[:10] != str(delivery_date)[:10]
    if moved:
        memo_lines.append(
            f"- 납품일: {_day_text(original_delivery_date)} → {_day_text(delivery_date)}"
        )
    for c in changes:
        if not _num(c["from"]):
            memo_lines.append(f"- {c['item']}: {amt(c['item'], c['to'])} 추가")
        elif not _num(c["to"]):
            memo_lines.append(f"- {c['item']}: {amt(c['item'], c['from'])} → 빼기")
        else:
            memo_lines.append(
                f"- {c['item']}: {amt(c['item'], c['from'])} → {amt(c['item'], c['to'])}"
            )
    path, total, warnings = _write_order_file(
        f"# 수정 발주서 — {supplier} ({order_id})",
        supplier,
        proposed_items,
        delivery_date,
        "\n".join(memo_lines),
    )
    # 발주서를 만든 뒤에만 장부에 남긴다 (실패한 수정이 원래 발주를 지우지 않게)
    record_order(order_id, supplier, delivery_date, proposed_items, "correction")
    return {
        "status": "corrected",
        "warnings": warnings,
        "sent": False,
        "order_id": order_id,
        "supplier": supplier,
        "delivery_date": delivery_date,
        "original_delivery_date": original_delivery_date or delivery_date,
        "changes": changes,
        "items": proposed_items,
        "total_est_cost": round(total),
        "file": str(path),
        "message": "사장님 확인을 받아 수정 발주서를 만들었습니다 (거래처 전송 연동 전).",
    }


TOOLS = [
    load_sales_history,
    load_order_history,
    analyze_consumption,
    recommend_order,
    reflect_demand_change,
    check_order_mistakes,
    submit_order_draft,
    request_order_correction,
]

APPROVAL_REQUIRED = ("submit_order_draft", "request_order_correction")

# ---- 예전 경로 호환: 다른 기능·테스트·brunch282 가 tools 에서 읽는 이름 ----------------------
# 읽기 전용. 조정값을 바꿀 때는 tools 가 아니라 policy 모듈에 넣는다 (여기 값을 바꾸면 효과 없음).
from restaurant_agent.features.sales_ordering.checks import (  # noqa: E402, F401
    assess_supply_vs_sales,
)
from restaurant_agent.features.sales_ordering.data import (  # noqa: E402, F401
    _md,
    _suppliers,
    _try_num,
    _weekdays,
    data_dir,
    drafts_dir,
    same_unit,
)
from restaurant_agent.features.sales_ordering.drafts import (  # noqa: E402, F401
    _entered_price,
)
from restaurant_agent.features.sales_ordering.forecast import (  # noqa: E402, F401
    _demand_usage,
    forecast_usage,
)
from restaurant_agent.features.sales_ordering.orders import (  # noqa: E402, F401
    _ledger_orders,
    _orders_by_item,
    _usage_adjustments,
    reset_order_ledger,
    usage_adjustments_path,
)
from restaurant_agent.features.sales_ordering.policy import (  # noqa: E402, F401
    CANNOT_CUT_ALERT_KRW,
)
