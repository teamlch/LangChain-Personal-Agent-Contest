"""기능 1 발주 추천: 납품일 재고(유통기한 반영)와 `build_recommendation`, 거래처 배송일."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from restaurant_agent.core.wording import amount as _amt  # 수량+단위 ('160판(30구)')
from restaurant_agent.core.wording import josa as _josa  # 받침에 맞는 조사
from restaurant_agent.features.sales_ordering import policy as P
from restaurant_agent.features.sales_ordering.data import (
    WEEKDAYS,
    ItemInfo,
    _cached_by_data,
    _clean,
    _inventory,
    _items,
    _md,
    _sales,
    _suppliers,
    order_deadline,
)
from restaurant_agent.features.sales_ordering.forecast import (
    _daily_forecasts,
    _daily_usage,
    _day_need,
    _sales_usage,
)
from restaurant_agent.features.sales_ordering.orders import (
    UsageChange,
    _orders_by_item,
    _usage_adjustments,
    late_orders_accepted,
)


def _covering_delivery(info: ItemInfo, day: date, now: datetime) -> tuple[date | None, bool]:
    """그날 쓸 재료가 들어오는 납품일 = 그날이나 그 전 마지막 납품. (납품일, 주문 마감 지남).

    그날 더 쓰는 양은 이 납품분을 늘려야 채울 수 있다 (그 뒤 납품은 늦음).
    """
    as_of = _inventory()[0]
    for k in range(0, 15):
        t = day - timedelta(days=k)
        if (as_of is not None and t <= as_of) or t < now.date():
            break
        if _undeliverable(info.supplier, t) or (
            info.delivery_days and t.weekday() not in info.delivery_days
        ):
            continue
        deadline = order_deadline(info.supplier, t)
        if deadline is None:
            deadline = datetime.combine(t - timedelta(days=1), datetime.max.time())
        return t, now > deadline
    return None, True


def _stock_at_delivery(
    item: str,
    target: date,
    as_of: date,
    stock: dict[str, float],
    usage: dict[date, dict[str, float]],
    orders: list[dict[str, Any]],
    exclude_order_id: str | None = None,
    less: dict[date, float] | None = None,
    expiry: bool = True,
) -> float:
    """납품일 예상 재고 = 마감 재고 − 납품 전날까지 소진 + 이미 넣어 둔 발주(납품일 당일 도착분까지).

    exclude_order_id: 지금 검사 중인 발주는 '이미 넣어 둔 발주'로 치지 않는다.
    """
    arrivals: dict[date, float] = defaultdict(float)
    for o in orders:
        if (
            o["item"] == item
            and as_of < o["delivery_date"] <= target
            and o["order_id"] != exclude_order_id
        ):
            arrivals[o["delivery_date"]] += o["qty"]
    info = _items().get(item)
    if (
        expiry
        and P.EXPIRY_AWARE_STOCK
        and info is not None
        and 0 < info.shelf_life_days < P.LONG_SHELF_DAYS
    ):
        return _usable_stock_at_delivery(
            item, info, target, as_of, stock, usage, orders, arrivals, less
        )
    # 하루씩: 그날 입고 → 그날 소진 (중간에 들어온 입고분도 납품일 전까지 소진된다)
    on_hand = stock.get(item, 0.0)
    for k in range(1, (target - as_of).days):
        day = as_of + timedelta(days=k)
        on_hand += arrivals[day]
        used = _day_need(item, day, usage)["qty"]
        if less and day in less:  # 그날 덜 쓰는 양 (소진 보정). 재고가 바닥이면 아낄 것도 없다
            used = max(0.0, used - less[day])
        on_hand = max(0.0, on_hand - used)
    return on_hand + arrivals[target]


def _usable_stock_at_delivery(
    item: str,
    info: ItemInfo,
    target: date,
    as_of: date,
    stock: dict[str, float],
    usage: dict[date, dict[str, float]],
    orders: list[dict[str, Any]],
    arrivals: dict[date, float],
    less: dict[date, float] | None,
) -> float:
    """유통기한을 본 납품일 재고: 이번 납품분이 버티는 기간 안에 실제로 쓸 수 있는 기존 재고.

    마감 재고는 먼저 들어온 것부터 쓴다고 보고(남은 재고는 최근 입고분), 입고일 + 유통기한이 지나면 버린다.
    예: 화요일에 받은 4일짜리 루꼴라가 금요일까지 남아 있어도 토요일 납품분의 재고로 치지 않는다.
    유통기한 안 입고분으로 설명되지 않는 재고(손으로 센 재고 등)는 상하지 않는다고 본다 (예전 계산과 같음).
    """
    shelf = info.shelf_life_days
    far = date.max
    lots: list[list[Any]] = []  # [유통기한 마지막 날, 수량], 오래된 것 먼저
    left = stock.get(item, 0.0)
    past = sorted(
        (o for o in orders if o["item"] == item and o["delivery_date"] <= as_of),
        key=lambda o: o["delivery_date"],
        reverse=True,
    )
    for o in past:
        exp = o["delivery_date"] + timedelta(days=shelf - 1)
        if left <= 1e-9 or exp <= as_of:
            break  # 마감 때 남아 있던 재고는 그때까지 상하지 않은 것: 더 오래된 입고분은 나이를 모른다
        take = min(left, float(o["qty"]))
        lots.insert(0, [exp, take])
        left -= take
    if left > 1e-9:
        lots.insert(0, [far, left])
    lots.sort(key=lambda x: x[0])

    def use(day: date, qty: float) -> float:
        used = 0.0
        for lot in lots:
            if qty <= 1e-9:
                break
            take = min(lot[1], qty)
            lot[1] -= take
            qty -= take
            used += take
        return used

    def drop_expired(day: date) -> None:
        lots[:] = [lot for lot in lots if lot[1] > 1e-9 and lot[0] > day]

    for k in range(1, (target - as_of).days):
        day = as_of + timedelta(days=k)
        if arrivals[day]:
            lots.append([day + timedelta(days=shelf - 1), arrivals[day]])
            lots.sort(key=lambda x: x[0])
        need = _day_need(item, day, usage)["qty"]
        if less and day in less:
            need = max(0.0, need - less[day])
        use(day, need)
        drop_expired(day)
    if arrivals[target]:
        lots.append([target + timedelta(days=shelf - 1), arrivals[target]])
        lots.sort(key=lambda x: x[0])
    # 이번 납품분이 버티는 기간: 그 안에 쓰는 양 + 기간이 끝나도 상하지 않고 남는 양만 재고로 친다
    usable = 0.0
    cover = info.cover_days(target)
    for k in range(cover):
        day = target + timedelta(days=k)
        usable += use(day, _day_need(item, day, usage)["qty"])
        drop_expired(day)
    return usable + sum(lot[1] for lot in lots)


def _usable_within_shelf(
    info: ItemInfo, start: date, usage: dict[date, dict[str, float]], low: bool | None = None
) -> float:
    """유통기한 안에 쓸 수 있는 양 (폐기 예상 판단용).

    폐기 쪽은 보수적으로(적게 쓴다고) 본다: 품절로 못 판 수요는 빼고 (WASTE_CHECK_USES_LOST),
    최근 수요가 줄었거나 변동이 큰 품목은 낮은 예측을 쓴다 (WASTE_CHECK_LOW, WASTE_CHECK_Z).
    """
    if not P.WASTE_CHECK_USES_LOST:
        usage = _sales_usage()
    total = 0.0
    for f in _daily_forecasts(info.item, start, info.shelf_life_days, usage):
        loss = f.get("loss", 0.0)
        sales = f["qty"] - loss
        if P.WASTE_CHECK_LOW if low is None else low:
            # 변동이 큰 품목은 평소보다 덜 팔리는 날도 있다 (품절 쪽 여유분과 같은 z 를 반대로)
            cut = min(P.WASTE_CHECK_Z * f.get("cv", 0.0), P.VARIABILITY_CAP_PCT / 100)
            sales = min(sales * (1 - cut), f.get("low", sales))
        total += sales + loss
    return total


def stock_age_warning(now: datetime | None) -> dict[str, Any] | None:
    """재고 기록이 now 보다 P.STALE_STOCK_DAYS 일 이상 지났으면 경고 (now 가 없으면 판단하지 않음).

    납품일 재고는 마지막 재고 기록에서 하루씩 예측 사용량을 빼서 구하므로, 기록이 오래될수록
    실제 재고와 멀어진다 (예: 12/16 재고로 12/30 납품분을 추천하면 거의 모든 품목이 0 에서 시작).
    """
    as_of = _inventory()[0]
    if now is None or as_of is None:
        return None
    days = (now.date() - as_of).days
    if days < P.STALE_STOCK_DAYS:
        return None
    return {
        "stock_as_of": as_of.isoformat(),
        "days_old": days,
        "message": (
            f"재고 기록이 {days}일 전({_md(as_of)} 마감) 것입니다. 그 뒤 사용량은 예측으로 채워 계산해서 "
            "실제 재고와 다를 수 있습니다. 오늘 재고를 입력하면 정확해집니다."
        ),
    }


def build_recommendation(
    target: date,
    demand_adjustment_pct: float = 0.0,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
    exclude_order_id: str | None = None,
    variability_z: float | None = None,
    now: datetime | None = None,
    usage_adjustments: bool = False,
    extra_usage: UsageChange | None = None,
) -> dict[str, Any]:
    """target 납품분 품목별 추천.

    extra_usage: 아직 기록하지 않은 소진 보정까지 넣어 계산한다 (plan_usage_change 의 미리보기).

    usage_adjustments: record_usage_adjustment 로 기록된 '그날 덜 쓸 양'을 반영한다.
    납품 전날까지의 날이면 납품일 재고가 그만큼 늘고, 발주가 책임지는 기간의 날이면 예상 소진이 준다.
    매출 마감 추천·발주 검사용. 기준 추천이 필요한 곳(매장 트윈 계산, 백테스트)은 끈 채로 부른다.
    """
    if variability_z is None:
        variability_z = P.VARIABILITY_Z
    items = _items()
    usage = _daily_usage()
    as_of, stock = _inventory()
    if not items or not usage or as_of is None:
        return {"status": "error", "message": "items/sales/recipes/inventory 데이터가 없습니다."}
    if target <= as_of:
        return {
            "status": "error",
            "message": f"재고 기준일({as_of}) 이후 날짜만 추천할 수 있습니다. target_date={target}",
        }
    if (target - as_of).days > P.MAX_HORIZON_DAYS:
        return {
            "status": "error",
            "message": f"재고 기준일({as_of})부터 {P.MAX_HORIZON_DAYS}일 안의 날짜만 추천할 수 있습니다 "
            f"(그 뒤는 재고 예측이 의미 없음). target_date={target}",
        }

    bad = _bad_pcts(demand_adjustment_pct, safety_stock_pct, max_waste_pct)
    if bad:
        return {"status": "error", "message": bad}
    factor = 1 + demand_adjustment_pct / 100
    orders_by_item = _orders_by_item()
    adjustments = _usage_adjustments(extra_usage) if (usage_adjustments or extra_usage) else {}
    rows = []
    for info in items.values():
        less_before = {
            day: sum(q for q, _ in adj)
            for (day, name), adj in adjustments.items()
            if name == info.item and as_of < day < target
        }
        at_delivery = _stock_at_delivery(
            info.item,
            target,
            as_of,
            stock,
            usage,
            orders_by_item.get(info.item, []),
            exclude_order_id,
        )
        at_usual = at_delivery
        if less_before:
            at_delivery = _stock_at_delivery(
                info.item,
                target,
                as_of,
                stock,
                usage,
                orders_by_item.get(info.item, []),
                exclude_order_id,
                less_before,
            )
        if info.delivery_days and target.weekday() not in info.delivery_days:
            days = ",".join(WEEKDAYS[w] for w in sorted(info.delivery_days))
            rows.append(
                {
                    "item": info.item,
                    "supplier": info.supplier,
                    "unit": info.unit,
                    "recommended_qty": 0,
                    "unit_price": _clean(info.unit_price),
                    "est_cost": 0,
                    "forecast_usage": 0,
                    "cover_days": 0,
                    "stock_at_delivery": _clean(at_delivery),
                    "buffer_pct": 0,
                    "basis": f"{_josa(info.supplier, '은')} {WEEKDAYS[target.weekday()]}요일 배송 없음 ({days})",
                    "notes": ["배송 요일이 아니라 이 날 납품분은 발주할 수 없음"],
                }
            )
            continue
        cover = info.cover_days(target)
        fc = _daily_forecasts(info.item, target, cover, usage)
        need = sum(f["qty"] for f in fc) * factor
        adjust_notes = []
        need_usual = need
        if adjustments:
            # 납품 전에 덜 쓰면 납품일 재고가 늘고(위 _stock_at_delivery), 발주가 책임지는 기간에
            # 덜 쓰면 필요량이 준다. 그날 예측보다 많이 빼지 않는다.
            for k in range(1, (target - as_of).days + cover):
                day = as_of + timedelta(days=k)
                for less, reason in adjustments.get((day, info.item), []):
                    if less > 0:
                        less = min(less, _day_need(info.item, day, usage)["qty"] * factor)
                    if less == 0:
                        continue
                    if day >= target:
                        need = max(0.0, need - less)
                    what = "덜 쓸 양" if less > 0 else "더 쓸 양"
                    adjust_notes.append(
                        f"{_md(day)} {reason or '사용량 변화'} → {what} {_amt(abs(less), info.unit)} 반영"
                    )

        buffer_pct = safety_stock_pct
        notes = []
        perishable = info.shelf_life_days <= cover + 1
        if perishable and max_waste_pct is not None and buffer_pct > max_waste_pct:
            buffer_pct = max_waste_pct
            notes.append(
                f"유통기한 {info.shelf_life_days}일 품목이라 여유분을 폐기 한도 {max_waste_pct}%로 제한"
            )

        if info.shelf_life_days >= P.LONG_SHELF_DAYS and P.LONG_SHELF_SAFETY_PCT > buffer_pct:
            buffer_pct = P.LONG_SHELF_SAFETY_PCT
            notes.append(
                f"유통기한 {info.shelf_life_days}일로 오래 가는 품목이라 여유분 {P.LONG_SHELF_SAFETY_PCT:g}%"
            )
        if variability_z > 0 and info.shelf_life_days <= P.VARIABILITY_MAX_SHELF:
            cv = max((f.get("cv", 0.0) for f in fc), default=0.0)
            var_pct = min(P.VARIABILITY_CAP_PCT, variability_z * cv * 100)
            if var_pct > buffer_pct:
                buffer_pct = var_pct
                notes.append(f"수요가 들쭉날쭉한 품목이라 여유분 {var_pct:.0f}% (요일별 변동 기준)")
        shortfall = need * (1 + buffer_pct / 100) - at_delivery
        qty = math.ceil(shortfall / info.pack_size - 1e-9) * info.pack_size if shortfall > 0 else 0
        # 포장 단위로 올린 몫이 폐기 한도를 넘기면, 여유분 없이도 버틸 수 있는 만큼만 시킨다.
        # (여유분 때문에 큰 포장을 하나 더 사서 버리는 일을 막는다. 예상 소진 자체는 항상 채운다.)
        if P.PACK_WASTE_GUARD and qty and info.shelf_life_days < 999:
            bare = need - at_delivery
            q_min = math.ceil(bare / info.pack_size - 1e-9) * info.pack_size if bare > 0 else 0
            if q_min < qty:
                supply = at_delivery + qty
                usable = _usable_within_shelf(info, target, usage, low=True) * factor
                waste = max(0.0, min(supply - usable, qty))
                limit = max_waste_pct if max_waste_pct is not None else P.DEFAULT_WASTE_ALERT_PCT
                if waste > 0 and waste / supply * 100 > limit:
                    notes.append(
                        f"포장 단위로 올리면 유통기한 안에 약 {_amt(waste, info.unit)} 폐기 예상이라 "
                        f"여유분을 빼고 {_josa(_amt(q_min, info.unit), '로')} 낮춤"
                    )
                    qty = q_min
        if (
            P.EXPIRY_SKIP_WASTE_SHARE
            and qty
            and P.EXPIRY_AWARE_STOCK
            and safety_stock_pct <= P.CONSERVATIVE_SAFETY_PCT
        ):
            naive = _stock_at_delivery(
                info.item,
                target,
                as_of,
                stock,
                usage,
                orders_by_item.get(info.item, []),
                exclude_order_id,
                less_before or None,
                expiry=False,
            )
            if need * (1 + buffer_pct / 100) - naive <= 0:  # 상할 재고 때문에만 사는 포장
                usable = _usable_within_shelf(info, target, usage, low=False) * factor
                waste = max(0.0, min(at_delivery + qty - usable, qty))
                if waste / qty > P.EXPIRY_SKIP_WASTE_SHARE:
                    notes.append(
                        f"남은 재고가 납품 전후로 상하지만, 새로 사도 유통기한 안에 약 "
                        f"{_josa(_amt(waste, info.unit), '을')} 버리게 되어 사지 않음 (품절될 수 있음)"
                    )
                    qty = 0
        if qty and info.shelf_life_days < P.LONG_SHELF_DAYS:
            in_shelf = _usable_within_shelf(info, target, usage, low=False) * factor
            if 0 < in_shelf < info.pack_size * 0.8:
                notes.append(
                    f"최소 포장 {_josa(_amt(info.pack_size, info.unit), '이')} 유통기한 {info.shelf_life_days}일 동안 "
                    f"쓰는 양 {_amt(in_shelf, info.unit)}보다 커서 사면 남고 안 사면 모자람 "
                    "→ 소포장 거래처나 이 재료를 쓰는 메뉴 조정 검토"
                )
        if adjust_notes:
            # 보정으로 포장 수가 바뀐 품목만 알린다 (0.01병 같은 자잘한 보정까지 보고에 올리지 않게)
            grow, pack = 1 + buffer_pct / 100, info.pack_size
            now_packs, usual_packs = (
                max(0, math.ceil((n * grow - a) / pack - 1e-9))
                for n, a in ((need, at_delivery), (need_usual, at_usual))
            )
            if now_packs != usual_packs:
                notes.extend(adjust_notes)
        if qty == 0:
            notes.append("납품일 재고로 발주 주기 동안 충분 → 발주 불필요")
        if info.pack_size > 1 and qty:
            notes.append(f"{_amt(info.pack_size, info.unit)} 단위로 올림")
        if info.daily_loss:
            notes.append(f"장부 외 손실 하루 {_amt(info.daily_loss, info.unit)} 포함")

        rows.append(
            {
                "item": info.item,
                "supplier": info.supplier,
                "unit": info.unit,
                "recommended_qty": _clean(qty),
                "unit_price": _clean(info.unit_price),
                "est_cost": round(qty * info.unit_price),
                "forecast_usage": _clean(need),
                "cover_days": cover,
                "stock_at_delivery": _clean(at_delivery),
                "buffer_pct": _clean(buffer_pct),
                "basis": f"{fc[0]['basis']}"
                + (f", 수요 보정 {demand_adjustment_pct:+g}%" if demand_adjustment_pct else ""),
                "notes": notes,
            }
        )

    # 보고표에 그대로 옮겨 쓸 글자 ('11판(30구)'): 모델이 숫자와 포장 단위를 '11 30구 판' 처럼 붙이지 않게
    for r in rows:
        for key in ("recommended_qty", "forecast_usage", "stock_at_delivery"):
            r[key.removesuffix("_qty") + "_text"] = _amt(r[key], r["unit"])

    by_supplier: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not r["recommended_qty"]:
            continue
        s = by_supplier.setdefault(r["supplier"], {"items": [], "est_cost": 0})
        s["items"].append({"item": r["item"], "qty": r["recommended_qty"], "unit": r["unit"]})
        s["est_cost"] += r["est_cost"]
    for name, s in by_supplier.items():
        deadline = order_deadline(name, target)
        if deadline is not None:
            s["order_by"] = deadline.strftime("%Y-%m-%d %H:%M")
            if now is not None and now > deadline:
                nxt = _next_feasible_delivery(name, target, now)
                accepted = late_orders_accepted(name)
                when = f"{_md(deadline.date())} {deadline:%H:%M}"
                s["late"] = {
                    "order_by": s["order_by"],
                    "next_delivery": nxt.isoformat() if nxt else None,
                    "late_accepted": accepted,
                    "message": (
                        f"주문 마감({when})이 지났지만 마감 뒤 발주 {accepted}건도 "
                        "그 납품일로 잡혀 왔습니다. 평소처럼 바로 주문하세요."
                        if accepted >= P.LATE_ACCEPTED_MIN
                        else f"주문 마감({when})이 지났습니다. 거래처가 받아주는지 확인하거나"
                        + (f", {_md(nxt)} 납품분으로 다시 계산하세요." if nxt else ".")
                    ),
                }
        terms = _suppliers().get(name)
        if terms and terms["min_order"] and s["est_cost"] < terms["min_order"]:
            fill = _min_order_fill(name, target, terms["min_order"] - s["est_cost"], usage)
            fill_text = ", ".join(
                f"{f['item']} {_amt(f['qty'], f['unit'])} {f['est_cost']:,}원" for f in fill
            )
            s["below_min_order"] = {
                "fill_suggestions": fill,
                "min_order": round(terms["min_order"]),
                "short_by": round(terms["min_order"] - s["est_cost"]),
                "delivery_fee": round(terms["delivery_fee"]),
                "message": (
                    f"최소 주문액 {terms['min_order']:,.0f}원에 {terms['min_order'] - s['est_cost']:,.0f}원 "
                    "모자랍니다. "
                    + (
                        f"그대로 주문하면 배송비 {terms['delivery_fee']:,.0f}원이 붙으니, "
                        if terms["delivery_fee"]
                        else "거래처가 받아주는지 확인하고, "
                    )
                    + (
                        f"며칠 안에 쓸 오래 가는 품목을 미리 채우면 맞출 수 있습니다: {fill_text}."
                        if fill
                        and sum(f["est_cost"] for f in fill) >= terms["min_order"] - s["est_cost"]
                        else "다음 배송일 발주와 합치거나 오래 가는 품목을 미리 채우는 것도 방법입니다."
                        + (f" (미리 채울 수 있는 품목: {fill_text})" if fill else "")
                    )
                ),
            }

    stale = stock_age_warning(now)
    return {
        "status": "ok",
        "target_date": target.isoformat(),
        "stock_as_of": as_of.isoformat(),
        **({"stock_warning": stale["message"]} if stale else {}),
        "demand_adjustment_pct": demand_adjustment_pct,
        "safety_stock_pct": safety_stock_pct,
        "max_waste_pct": max_waste_pct,
        "lines": rows,
        "by_supplier": by_supplier,
        "total_est_cost": sum(s["est_cost"] for s in by_supplier.values()),
        "deadlines": sorted(
            (
                {"supplier": n, "order_by": v["order_by"]}
                for n, v in by_supplier.items()
                if "order_by" in v
            ),
            key=lambda x: x["order_by"],
        ),
    }


def _min_order_fill(
    supplier: str, target: date, short_by: float, usage: dict[date, dict[str, float]]
) -> list[dict[str, Any]]:
    """최소 주문액 미달분을 채울 후보: 같은 거래처의 오래 가는 품목 중 곧 쓸 것 (오래 가는 것부터)."""
    picks: list[dict[str, Any]] = []
    total = 0.0
    items = [
        i
        for i in _items().values()
        if i.supplier == supplier
        and i.shelf_life_days >= P.MIN_ORDER_FILL_SHELF
        and i.unit_price > 0
    ]
    for info in sorted(items, key=lambda i: (-i.shelf_life_days, i.item)):
        if total >= short_by:
            break
        start = target + timedelta(days=info.cover_days(target))
        days = min(P.MIN_ORDER_FILL_DAYS, info.shelf_life_days - info.cover_days(target))
        soon = sum(f["qty"] for f in _daily_forecasts(info.item, start, max(0, days), usage))
        packs = math.floor(soon / info.pack_size + 1e-9)  # 그 안에 다 쓸 만큼만 (올림하지 않음)
        if packs <= 0:
            continue
        need_packs = math.ceil((short_by - total) / (info.pack_size * info.unit_price) - 1e-9)
        packs = min(packs, max(1, need_packs))
        qty = packs * info.pack_size
        cost = round(qty * info.unit_price)
        picks.append({"item": info.item, "qty": _clean(qty), "unit": info.unit, "est_cost": cost})
        total += cost
    return picks


def _supplier_days(supplier: str) -> set[int]:
    """거래처가 배송하는 요일(월=0). 모르면 빈 집합 (제약 없음)."""
    days: set[int] = set()
    for info in _items().values():
        if info.supplier == supplier:
            days |= set(info.delivery_days)
    return days


@_cached_by_data
def _closed_weekdays() -> frozenset[int]:
    """매장 정기 휴무 요일: 최근 4주 매출에 한 번도 없는 요일 (2주 넘게 자료가 있을 때만)."""
    days = sorted({s["date"] for s in _sales()})
    if not days:
        return frozenset()
    last = days[-1]
    window = [d for d in days if d > last - timedelta(days=28)]
    if (last - window[0]).days + 1 < 14:
        return frozenset()
    opened = {d.weekday() for d in window}
    return frozenset(wd for wd in range(7) if wd not in opened)


def _usually_meets_min(supplier: str, history: list[dict[str, Any]], min_order: float) -> bool:
    """이 거래처 발주가 평소(절반 이상) 최소 주문액을 채웠는지. 늘 못 채우던 곳이면 배송비가 일상이라 알리지 않는다."""
    totals: dict[str, float] = defaultdict(float)
    for o in history:
        if o["supplier"] == supplier:
            totals[o["order_id"]] += o["qty"] * o["unit_price"]
    if not totals:
        return True
    return sum(t >= min_order for t in totals.values()) / len(totals) >= 0.5


def _undeliverable(supplier: str, day: date) -> tuple[str, str] | None:
    """그 날 받을 수 없으면 (종류, 이유)."""
    if day.weekday() in _closed_weekdays():
        return (
            "store_closed",
            f"매장 정기 휴무일({WEEKDAYS[day.weekday()]})이라 받을 사람이 없습니다",
        )
    days = _supplier_days(supplier)
    if days and day.weekday() not in days:
        listed = "·".join(WEEKDAYS[w] for w in sorted(days))
        return "not_delivery_day", f"{_josa(supplier, '은')} {listed}요일에만 배송합니다"
    return None


def _next_feasible_delivery(supplier: str, after: date, now: datetime | None) -> date | None:
    """now 에 주문해서 받을 수 있는 그 거래처의 가장 빠른 납품일 (after 이후, 매장 휴무일 제외)."""
    days = _supplier_days(supplier)
    closed = _closed_weekdays()
    for k in range(1, 15):
        d = after + timedelta(days=k)
        if (days and d.weekday() not in days) or d.weekday() in closed:
            continue
        deadline = order_deadline(supplier, d)
        if now is None or deadline is None or deadline >= now:
            return d
    return None


def _bad_pcts(
    demand_adjustment_pct: float, safety_stock_pct: float, max_waste_pct: float | None
) -> str | None:
    """비율 인자가 말이 안 되는 범위면 이유를, 괜찮으면 None."""
    checks = [
        (demand_adjustment_pct, -100, 500, "demand_adjustment_pct"),
        (safety_stock_pct, 0, 100, "safety_stock_pct"),
    ]
    if max_waste_pct is not None:
        checks.append((max_waste_pct, 0, 100, "max_waste_pct"))
    for value, lo, hi, name in checks:
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not lo <= value <= hi:
            return f"{name} 는 {lo}~{hi} 사이여야 합니다 (받은 값: {value})."
    return None
