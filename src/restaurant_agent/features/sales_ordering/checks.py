"""기능 1 발주 실수 검사: 넣은 발주를 매출·재고·장부와 맞춰 본다."""

from __future__ import annotations

import difflib
import math
import re
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from restaurant_agent.core.wording import amount as _amt  # 수량+단위 ('160판(30구)')
from restaurant_agent.core.wording import josa as _josa  # 받침에 맞는 조사
from restaurant_agent.features.sales_ordering import policy as P
from restaurant_agent.features.sales_ordering.data import (
    _clean,
    _inventory,
    _items,
    _md,
    _num,
    _suppliers,
    _try_num,
    order_deadline,
    same_unit,
)
from restaurant_agent.features.sales_ordering.forecast import _daily_forecasts, _daily_usage
from restaurant_agent.features.sales_ordering.orders import (
    _ledger_orders,
    _orders,
    _orders_by_item,
    _usage_adjustments,
    is_draft,
    late_orders_accepted,
)
from restaurant_agent.features.sales_ordering.recommend import (
    _bad_pcts,
    _next_feasible_delivery,
    _stock_at_delivery,
    _undeliverable,
    _usable_within_shelf,
    _usually_meets_min,
    build_recommendation,
    stock_age_warning,
)


def assess_supply_vs_sales(
    item: str,
    qty: float,
    delivery_date: date,
    max_waste_pct: float | None = None,
    exclude_order_id: str | None = None,
) -> dict[str, Any] | None:
    """발주량을 매출로 예측한 소진량과 비교해 너무 적거나 많은지 판단한다.

    공급량 = 납품일 예상 재고 + 이번 발주량.
    - 너무 적음: 공급량 < 발주 주기 동안 예상 소진량 → 품절 예상일 계산
    - 너무 많음: 유통기한 안에 다 못 써서 버릴 양이 폐기 기준을 넘거나, 공급량이 주기 소진량의 2배 이상
    문제가 없으면 None.
    """
    info = _items().get(item)
    usage = _daily_usage()
    as_of, stock = _inventory()
    if info is None or not usage or as_of is None or delivery_date <= as_of:
        return None

    at_delivery = _stock_at_delivery(
        item, delivery_date, as_of, stock, usage, _orders_by_item().get(item, []), exclude_order_id
    )
    supply = at_delivery + qty
    cover = info.cover_days(delivery_date)
    cycle_fc = _daily_forecasts(item, delivery_date, cover, usage)
    need = sum(f["qty"] for f in cycle_fc)
    if need <= 0:
        return None
    base = {
        "item": item,
        "supply": _clean(supply),
        "stock_at_delivery": _clean(at_delivery),
        "cycle_usage": _clean(need),
        "cover_days": cover,
        "basis": cycle_fc[0]["basis"],
    }

    if supply < need:
        remaining, stockout = supply, None
        for k, f in enumerate(cycle_fc):
            remaining -= f["qty"]
            if remaining < 0:
                stockout = delivery_date + timedelta(days=k)
                break
        short = need - supply
        when = f" {_md(stockout)} 영업 중 품절이 예상됩니다" if stockout else ""
        return {
            **base,
            "kind": "order_too_small",
            "severity": "high" if supply < need * P.SHORTAGE_HIGH else "medium",
            "shortage": _clean(short),
            "stockout_date": stockout.isoformat() if stockout else None,
            "message": (
                f"{item} {_amt(qty, info.unit)}: 납품일 재고 {_josa(_amt(at_delivery, info.unit), '을')} "
                f"더해도 다음 입고 전까지 {cover}일 예상 소진 {_amt(need, info.unit)}보다 "
                + (
                    f"{_amt(short, info.unit)} 부족해{when}."
                    if when
                    else f"{_amt(short, info.unit)} 부족합니다."
                )
            ),
        }

    # 포장 단위 때문에 어쩔 수 없는 초과는 실수가 아니다: 한 포장을 빼도 필요량을 채울 때만 '너무 많음'.
    # 한 포장을 빼면 모자라는데 폐기도 예상되면, 고칠 수는 없으니 '참고'로 양쪽 위험을 알린다.
    pack_bound = qty < info.pack_size or supply - info.pack_size < need

    usable = _usable_within_shelf(info, delivery_date, usage)
    waste = max(0.0, min(supply - usable, qty))  # 기존 재고부터 쓴다고 보고, 이번 발주분 중 남는 양
    waste_pct = waste / supply * 100 if supply else 0.0
    limit = max_waste_pct if max_waste_pct is not None else P.DEFAULT_WASTE_ALERT_PCT
    # 수정 요청(high)은 평소 예측으로도 폐기가 날 때만. 수요가 줄 때만 폐기라면 '참고'.
    usable_mid = _usable_within_shelf(info, delivery_date, usage, low=False)
    waste_mid = max(0.0, min(supply - usable_mid, qty))
    sure = P.REQUEST_NEEDS_MEDIAN_WASTE is False or waste_mid / supply * 100 > limit
    if pack_bound:
        if P.WASTE_TRADEOFF_NOTE and waste > 0 and waste_pct > limit:
            return {
                **base,
                "kind": "order_too_large",
                "severity": "medium",
                "tradeoff": True,
                "expected_waste": _clean(waste),
                "expected_waste_cost": round(waste * info.unit_price),
                "message": (
                    f"{item} {_amt(qty, info.unit)}: 유통기한 {info.shelf_life_days}일 안에 약 "
                    f"{_josa(_amt(waste, info.unit), '이')} 폐기될 수 있습니다"
                    f"({round(waste * info.unit_price):,}원어치). "
                    f"다만 한 포장을 빼면 다음 입고 전까지 모자라서 줄이라고는 못 합니다. "
                    f"남은 재고를 먼저 쓰는 메뉴를 권하는 등 소진 계획을 세워 두세요."
                ),
            }
        return None
    if waste > 0 and waste_pct > limit:
        return {
            **base,
            "kind": "order_too_large",
            "severity": "high" if sure else "medium",
            "expected_waste": _clean(waste),
            "expected_waste_cost": round(waste * info.unit_price),
            "message": (
                f"{item} {_amt(qty, info.unit)}: 유통기한 {info.shelf_life_days}일 동안 예상 소진은 "
                f"{_amt(usable, info.unit)}뿐이라 약 {_josa(_amt(waste, info.unit), '이')} 폐기될 "
                f"것으로 보입니다({round(waste * info.unit_price):,}원어치, 폐기 한도 {limit:g}% 초과)."
                + ("" if sure else " 평소만큼 팔리면 괜찮지만 최근처럼 덜 팔리면 남습니다.")
            ),
        }
    week = _daily_forecasts(
        item, delivery_date, min(info.shelf_life_days, P.OVERSTOCK_MAX_DAYS), usage
    )
    if supply >= need * P.OVERSTOCK_RATIO and supply > sum(f["qty"] for f in week):
        return {
            **base,
            "kind": "order_too_large",
            "severity": "medium",
            "expected_waste": 0,
            "message": (
                f"{item} {_amt(qty, info.unit)}: 공급량 {_josa(_amt(supply, info.unit), '은')} "
                f"다음 입고 전까지 {cover}일 예상 소진 {_amt(need, info.unit)}의 "
                f"{supply / need:.1f}배이고, {len(week)}일 동안 써도 남습니다. 재고가 오래 묶입니다."
            ),
        }
    return None


def _guess_item(name: str, supplier: str, master: dict[str, Any]) -> list[str]:
    """등록되지 않은 품목명 → 뜻했을 품목 (비슷한 글자, 또는 이름 일부만 적은 경우)."""
    close = difflib.get_close_matches(name, list(master), n=1, cutoff=0.6)
    if close:
        return close
    key = re.sub(r"\s+", "", name)
    if len(key) < 2:
        return []
    part = [m for m in master if key in re.sub(r"\s+", "", m) or re.sub(r"\s+", "", m) in key]
    ours = [m for m in part if master[m].supplier == supplier]
    for pool in (ours, part):
        if len(pool) == 1:  # 하나로 좁혀질 때만 (여럿이면 짐작하지 않는다)
            return pool
    return []


def _guess_delivery(order_id: str) -> tuple[date | None, bool]:
    """납품일이 없을 때: 발주번호 속 날짜 + 1일, 그것도 없으면 재고 기준일 다음 날 (짐작했는지 함께)."""
    m = re.search(r"(\d{8})", order_id)
    try:
        if m:
            return datetime.strptime(m.group(1), "%Y%m%d").date() + timedelta(days=1), False
    except ValueError:  # 발주번호 속 8자리가 날짜가 아님
        pass
    if _inventory()[0] is not None:
        # 날짜를 모르면 매출 비교를 건너뛰지 말고, 재고 기준일 다음 날 납품으로 본다
        return _inventory()[0] + timedelta(days=1), True
    return None, False


def _reduced_by_usage_change(delivery: date | None) -> dict[str, tuple[float, list[str]]]:
    """이 납품분이 책임지는 날에 '덜 쓸 양'(결근·동네 일정 감소)이 기록된 품목 → (덜 쓸 양 합, 사유들)."""
    if delivery is None:
        return {}
    items = _items()
    out: dict[str, tuple[float, list[str]]] = {}
    for (day, item), entries in sorted(_usage_adjustments().items()):
        if day < delivery or (day - delivery).days > 14 or sum(q for q, _ in entries) <= 0:
            continue
        info = items.get(item)
        if info is None:
            continue
        covering = None  # 그날 쓸 재료가 들어오는 납품 = 그날이나 그 전 마지막 배송일
        for k in range((day - delivery).days + 1):
            t = day - timedelta(days=k)
            if _undeliverable(info.supplier, t) or (
                info.delivery_days and t.weekday() not in info.delivery_days
            ):
                continue
            covering = t
            break
        if covering == delivery:
            less, whys = out.get(item, (0.0, []))
            out[item] = (
                less + sum(q for q, _ in entries),
                whys + [f"{_md(day)} {r}".strip() for q, r in entries if q > 0],
            )
    return out


def find_order_mistakes(
    order_id: str,
    supplier: str,
    items: list[dict[str, Any]],
    delivery_date: date | None = None,
    safety_stock_pct: float = 10.0,
    max_waste_pct: float | None = None,
    ordered_at: datetime | None = None,
    correction_of: str | None = None,
    replaced_draft: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """replaced_draft: 이 발주가 대신한 승인 발주서의 품목 (replace_drafts). 빠진 품목을 알린다."""
    bad = _bad_pcts(0.0, safety_stock_pct, max_waste_pct)
    if bad:
        return {"status": "error", "message": bad}
    master = _items()
    all_orders = _orders()
    history = [o for o in all_orders if o["order_id"] != order_id]
    history_by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in history:
        history_by_item[o["item"]].append(o)
    issues: list[dict[str, Any]] = []

    def add(severity: str, kind: str, item: str | None, message: str, **extra: Any) -> None:
        issues.append(
            {"severity": severity, "type": kind, "item": item, "message": message, **extra}
        )

    delivery_assumed = False
    if delivery_date is None:
        delivery_date, delivery_assumed = _guess_delivery(order_id)

    # 같은 발주번호: 이미 시스템에 들어간 '이 발주' 자체면 정상. 내용이 다를 때만 알린다.
    same_id = [o for o in all_orders if o["order_id"] == order_id]
    if same_id and correction_of != order_id:  # 정정 발주(correction_of)면 같은 번호가 정상
        before_qty: dict[str, float] = defaultdict(float)
        for o in same_id:
            before_qty[o["item"]] += o["qty"]
        now_qty: dict[str, float] = defaultdict(float)
        for line in items:
            if isinstance(line, dict) and str(line.get("item") or "").strip():
                now_qty[str(line["item"]).strip()] += _try_num(line.get("qty")) or 0.0
        diffs = []
        if any(o["supplier"] != supplier for o in same_id):
            diffs.append(f"다른 거래처({same_id[0]['supplier']})")
        if (
            delivery_date is not None
            and not delivery_assumed
            and any(o["delivery_date"] != delivery_date for o in same_id)
        ):
            diffs.append(f"다른 납품일({_md(same_id[0]['delivery_date'])})")
        corrected = any(o.get("source") == "correction" for o in same_id)
        if {k: round(v, 3) for k, v in before_qty.items()} != {
            k: round(v, 3) for k, v in now_qty.items()
        }:
            diffs.append("다른 품목·수량")
        if diffs:
            add(
                "high",
                "duplicate_order_id",
                None,
                (
                    f"발주 {_josa(order_id, '은')} 이미 수정 발주로 고쳐 두었습니다. "
                    "고치기 전 내용으로 다시 넣은 건지 확인하세요."
                    if corrected
                    else f"발주번호 {_josa(order_id, '은')} 이미 {', '.join(diffs)}으로 등록돼 있습니다. "
                    "번호를 잘못 쓴 건지, 정정한 건지 확인하세요."
                ),
            )

    # 입력이 빠진 발주: 이런 발주는 수정안을 만들지 않고 사장님께 확인만 받는다
    if not items:
        add(
            "high",
            "empty_order",
            None,
            "발주에 품목이 하나도 없습니다. 입력이 빠졌는지 확인하세요.",
        )
    if not supplier.strip():
        add(
            "high",
            "missing_supplier",
            None,
            "거래처가 비어 있습니다. 어느 거래처 발주인지 확인하세요.",
        )
    if not order_id.strip():
        add("high", "missing_order_id", None, "발주번호가 비어 있습니다.")
    if (
        correction_of
        and not same_id
        and not any(o["order_id"] == correction_of for o in all_orders)
    ):
        add(
            "high",
            "correction_target_missing",
            None,
            f"고치려는 원래 발주({correction_of})를 찾지 못했습니다. 발주번호를 확인하세요.",
        )
    if (
        delivery_date is not None
        and not delivery_assumed
        and ordered_at is not None
        and (delivery_date - ordered_at.date()).days > P.FAR_DELIVERY_DAYS
    ):
        add(
            "high",
            "far_delivery",
            None,
            f"납품일 {_md(delivery_date)}이 발주한 날보다 "
            f"{(delivery_date - ordered_at.date()).days}일 뒤입니다. 날짜를 확인하세요.",
        )

    # 거래처가 배송하지 않는 요일·매장 휴무일 납품 → 받을 수 있는 날로 바꾸자고 제안
    original_delivery = delivery_date
    proposed_delivery: date | None = None
    if delivery_date is not None and not delivery_assumed:
        problem = _undeliverable(supplier, delivery_date)
        if problem:
            kind, why = problem
            proposed_delivery = _next_feasible_delivery(supplier, delivery_date, ordered_at)
            add(
                "high",
                kind,
                None,
                f"납품일 {_md(delivery_date)}: {why}."
                + (
                    f" {_md(proposed_delivery)} 납품으로 바꾸기를 제안합니다."
                    if proposed_delivery
                    else " 받을 수 있는 날로 바꿔 주세요."
                ),
                suggested_delivery_date=(
                    proposed_delivery.isoformat() if proposed_delivery else None
                ),
            )
            if proposed_delivery:
                delivery_date = proposed_delivery  # 아래 수량 검사는 바꿀 납품일 기준으로

    recommendation = None
    if delivery_date is not None:
        rec = build_recommendation(
            delivery_date,
            0.0,
            safety_stock_pct,
            max_waste_pct,
            exclude_order_id=order_id,
            usage_adjustments=True,
        )
        if rec["status"] == "ok":
            recommendation = {r["item"]: r for r in rec["lines"]}

    deadline = order_deadline(supplier, delivery_date) if delivery_date else None
    late = ordered_at is not None and deadline is not None and ordered_at > deadline
    if late and not delivery_assumed:
        accepted = late_orders_accepted(supplier, before=ordered_at.date())
        if accepted >= P.LATE_ACCEPTED_MIN:
            # 이 거래처는 늦은 주문도 그 납품일로 받아 왔다: 확인까지는 필요 없고 알려만 둔다
            add(
                "medium",
                "past_cutoff_usual",
                None,
                f"{supplier} 주문 마감({_md(deadline.date())} {deadline:%H:%M}) 뒤에 들어간 발주입니다. "
                f"지금까지 마감 뒤 발주 {accepted}건도 그 납품일로 잡혔으니 평소대로라면 괜찮습니다.",
                order_by=deadline.strftime("%Y-%m-%d %H:%M"),
                late_accepted=accepted,
            )
        else:
            nxt = _next_feasible_delivery(supplier, delivery_date, ordered_at)
            add(
                "high",
                "past_cutoff",
                None,
                f"{supplier} 주문 마감({_md(deadline.date())} {deadline:%H:%M})이 지나 들어간 발주입니다. "
                f"{_md(delivery_date)} 납품이 되는지 거래처에 확인하세요"
                + (f" (안 되면 {_md(nxt)} 납품)." if nxt else "."),
                order_by=deadline.strftime("%Y-%m-%d %H:%M"),
            )

    stock_as_of = _inventory()[0]
    today = ordered_at.date() if ordered_at else None
    if delivery_assumed:
        pass  # 납품일을 짐작한 경우 날짜가 지났다고 따지지 않는다 (입력에 납품일이 없었음)
    elif delivery_date is not None and today is not None and delivery_date <= today:
        add(
            "high",
            "past_delivery",
            None,
            f"납품일({_md(delivery_date)})이 발주한 날({_md(today)})과 같거나 이전입니다. "
            "날짜를 확인하세요.",
        )
    elif delivery_date is not None and stock_as_of is not None and delivery_date <= stock_as_of:
        if today is None:
            add(
                "high",
                "past_delivery",
                None,
                f"납품일({_md(delivery_date)})이 재고 기준일({_md(stock_as_of)})과 같거나 이전입니다. "
                "날짜를 확인하세요 (수량 비교는 건너뜀).",
            )
        else:  # 발주는 정상인데 재고 자료가 그보다 새것: 날짜 문제가 아니라 비교만 못 한다
            add(
                "medium",
                "stale_stock",
                None,
                f"재고 자료가 {_md(stock_as_of)} 마감 기준이라 그 전 납품({_md(delivery_date)})분은 "
                "수량을 매출과 비교하지 않았습니다.",
            )

    # 같은 품목이 여러 줄이면 합쳐서 본다 (줄마다 따로 비교하면 엉뚱한 수량 경고가 붙음)
    merged: dict[str, dict[str, Any]] = {}
    for line in items:
        raw_name = line.get("item") if isinstance(line, dict) else None
        name = str(raw_name).strip() if raw_name is not None else ""
        if not name:
            add("high", "missing_item_name", None, f"{len(merged) + 1}번째 줄에 품목명이 없습니다.")
            continue
        q = _try_num(line.get("qty"))
        if q is None:
            add(
                "high",
                "invalid_qty",
                name,
                f"{name} 수량을 숫자로 읽을 수 없습니다 (입력: '{line.get('qty')}').",
            )
            q = 0.0
        if name in merged:
            merged[name]["qty"] += q
            merged[name]["lines"] += 1
        else:
            merged[name] = {**line, "qty": q, "lines": 1, "bad_qty": False}
        if _try_num(line.get("qty")) is None:
            merged[name]["bad_qty"] = True
    seen_items = set(merged)  # 누락 판단용 (오타로 보이는 품목은 원래 품목으로 친다)
    corrections: dict[str, float | int | None] = {}  # 품목 → 제안 수량 (매출 기반 과소/과다)
    renames: dict[str, str] = {}  # 오타로 보이는 품목 → 등록된 품목
    additions: dict[str, float | int] = {}  # 빠진 평소 품목 → 제안 수량

    for name, line in merged.items():
        qty = line["qty"]
        unit = line.get("unit")
        if line["lines"] > 1:
            known = master.get(name)
            total = _amt(qty, unit or (known.unit if known else ""))
            add(
                "high",
                "duplicate_line",
                name,
                f"같은 발주 안에 {_josa(name, '이')} {line['lines']}줄 들어 있습니다 (합계 {total}).",
            )

        info = master.get(name)
        if info is None:
            guess = _guess_item(name, supplier, master)
            if guess:
                seen_items.add(guess[0])
                guessed = _josa(f"'{guess[0]}'", "을")
                msg = f"{_josa(name, '은')} 등록된 품목이 아닙니다. {guessed} 말씀하신 건가요?"
            else:
                msg = f"{_josa(name, '은')} 등록된 품목이 아닙니다. 품목명을 확인하세요."
            add("medium", "unknown_item", name, msg, suggestion=guess[0] if guess else None)
            if not guess or guess[0] in merged:
                continue
            # 오타로 보이면 원래 품목으로 보고 나머지 검사도 한다 (400마리 같은 실수를 놓치지 않게)
            renames[name] = guess[0]
            info = master[guess[0]]
        if line["bad_qty"]:
            # 수량을 못 읽었으면 추천량을 제안한다 (0 으로 고치자고 하면 안 됨)
            rec_line = recommendation.get(info.item) if recommendation else None
            corrections[name] = rec_line["recommended_qty"] if rec_line else None
            if corrections[name] is None:
                corrections.pop(name)
            continue
        if supplier.strip() and info.supplier != supplier:
            add(
                "medium",
                "supplier_mismatch",
                name,
                f"{_josa(name, '은')} 평소 {info.supplier}에서 받는 품목입니다.",
            )
        unit_ok = not unit or same_unit(unit, info.unit)
        if not unit_ok:
            given = _josa(f"'{unit}'", "로")
            add(
                "high",
                "unit_mismatch",
                name,
                f"단위가 {given} 입력됐습니다. 평소 단위는 '{info.unit}'입니다.",
            )
        if qty <= 0:
            add("high", "invalid_qty", name, f"{name} 수량이 {_clean(qty)}입니다.")
            continue

        key = info.item  # 오타였다면 등록된 품목명
        past = history_by_item.get(key, [])
        recent = [
            o["qty"] for o in past if delivery_date is None or o["delivery_date"] < delivery_date
        ][-28:]
        if recent and unit_ok:
            typical = statistics.median(recent)
            ratio = qty / typical if typical else math.inf
            if ratio >= P.QTY_RATIO_ALERT or ratio <= 1 / P.QTY_RATIO_ALERT:
                hint = ""
                typo_qty = None
                if P.TYPO_RATIO <= ratio <= 12:
                    typo_qty = qty / 10
                    meant = _josa(_amt(qty / 10, info.unit), "을")
                    hint = f" {meant} 넣으려다 0을 하나 더 입력했을 수 있습니다."
                elif 0.08 <= ratio <= 1 / P.TYPO_RATIO:
                    typo_qty = qty * 10
                    meant = _josa(_amt(qty * 10, info.unit), "을")
                    hint = f" {meant} 넣으려다 0을 하나 빠뜨렸을 수 있습니다."
                add(
                    "high",
                    "qty_outlier",
                    name,
                    f"{name} {_amt(qty, info.unit)}: 평소 발주량 중앙값 {_amt(typical, info.unit)}의 "
                    f"{ratio:,.1f}배입니다.{hint}",
                    typical_qty=_clean(typical),
                    ratio=round(ratio, 2),
                    typo_qty=_clean(typo_qty) if typo_qty is not None else None,
                    unit=info.unit,
                )

        # 단위가 다르면 수량 비교가 의미 없으므로 매출 기반 비교는 하지 않는다
        sales_issue = (
            assess_supply_vs_sales(key, qty, delivery_date, max_waste_pct, order_id)
            if delivery_date is not None and unit_ok
            else None
        )
        rec_line = recommendation.get(key) if recommendation and unit_ok else None
        if sales_issue and rec_line:
            # 추천 수량(여유분 포함)과 방향이 맞을 때만 경고: '너무 많음'인데 추천이 같거나 더 많으면 아님
            rq = rec_line["recommended_qty"]
            if sales_issue["kind"] == "order_too_large" and rq >= qty:
                if sales_issue.get("tradeoff"):
                    # 이미 '줄이면 모자람' 을 말하는 참고 사항. 추천대로 넣었으니 '과다'로 몰지 않는다
                    sales_issue["within_recommendation"] = True
                elif sales_issue.get("expected_waste"):
                    # 폐기 위험은 있지만 덜 시키면 품절 위험: 고치라고는 못 하고 알려만 둔다
                    sales_issue["severity"] = "medium"
                    sales_issue["within_recommendation"] = (
                        True  # 추천대로 넣은 것: '과다'로 몰지 않는다
                    )
                    sales_issue["message"] += (
                        f" 다만 품절 대비 추천량도 {_josa(_amt(rq, info.unit), '이라')} 줄이면 품절 위험이 있습니다."
                    )
                else:
                    sales_issue = None
            elif sales_issue["kind"] == "order_too_small" and rq <= qty:
                sales_issue = None
        if (
            sales_issue
            and sales_issue["kind"] == "order_too_large"
            and sales_issue["severity"] == "high"
            and 0 < (sales_issue.get("expected_waste_cost") or 0) < P.MIN_WASTE_REQUEST_WON
            and (sales_issue.get("expected_waste") or 0) < info.pack_size
        ):
            sales_issue["severity"] = "medium"  # 한 포장도 안 되는 몇천 원어치 폐기: 알려만 둔다
        if sales_issue:
            msg = sales_issue.pop("message")
            sev = sales_issue.pop("severity")
            kind = sales_issue.pop("kind")
            sales_issue.pop("item")
            suggested = rec_line["recommended_qty"] if rec_line else None
            request = P._is_request(kind, sev)
            if suggested is not None and request:
                msg += f" 추천 {_josa(_amt(suggested, info.unit), '로')} 고치기를 제안합니다."
            elif suggested is not None:
                msg += f" (참고: 추천 {_amt(suggested, info.unit)})"
            add(
                sev,
                kind,
                name,
                msg,
                ordered_qty=_clean(qty),
                suggested_qty=suggested,
                **sales_issue,
            )
            if request:
                corrections[name] = suggested

        if rec_line and not sales_issue:
            r = rec_line
            rq = r["recommended_qty"]
            if rq and abs(qty - rq) / rq >= P.RECOMMEND_GAP_ALERT:
                add(
                    "medium",
                    "far_from_recommendation",
                    name,
                    f"{name} 추천량은 {_amt(rq, info.unit)}인데 {_amt(qty, info.unit)} 입력됐습니다. "
                    f"추천은 예상 소진 {_amt(r['forecast_usage'], info.unit)}, 납품일 재고 "
                    f"{_amt(r['stock_at_delivery'], info.unit)} 기준입니다. (참고)",
                    recommended_qty=rq,
                    suggested_qty=rq,
                )

        new_price = _try_num(line.get("unit_price"))
        if new_price and past:  # 단가를 안 적었으면(빈 값) 비교하지 않는다
            last_price = past[-1]["unit_price"]
            typo = last_price and (
                new_price >= last_price * P.PRICE_TYPO_RATIO
                or new_price <= last_price / P.PRICE_TYPO_RATIO
            )
            if typo:
                add(
                    "high",
                    "price_typo",
                    name,
                    f"{name} 단가 {new_price:,.0f}원: 직전 {last_price:,.0f}원의 "
                    f"{new_price / last_price:,.1f}배입니다. 자릿수를 잘못 입력했을 수 있습니다.",
                )
            elif last_price and abs(new_price - last_price) / last_price >= P.PRICE_CHANGE_ALERT:
                add(
                    "medium",
                    "price_change",
                    name,
                    f"{name} 단가 {_clean(new_price)}원: 직전 {_clean(last_price)}원 대비 "
                    f"{(new_price - last_price) / last_price:+.0%} 입니다.",
                )

        if delivery_date is not None:
            dup = sorted(
                {
                    "승인한 발주서"
                    if is_draft(o["order_id"], o.get("source", ""))
                    else o["order_id"]
                    for o in past
                    if o["delivery_date"] == delivery_date
                }
            )
            if dup:
                add(
                    "high",
                    "duplicate_delivery",
                    name,
                    f"{_md(delivery_date)} 납품분 {_josa(name, '은')} 이미 "
                    f"{_josa(', '.join(dup), '로')} 발주돼 있습니다.",
                )

    # 평소 같은 거래처에 함께 넣던 품목 누락. 같은 거래처·같은 납품일 발주가 따로 있으면
    # 이번 발주는 추가분이라 보고 건너뛴다 (빠진 품목은 그쪽에 들어 있을 수 있다).
    same_day_other = delivery_date is not None and any(
        o["supplier"] == supplier and o["delivery_date"] == delivery_date for o in history
    )
    supplier_orders: dict[str, set[str]] = defaultdict(set)
    for o in history:
        if o["supplier"] == supplier:
            supplier_orders[o["order_id"]].add(o["item"])
    if supplier_orders and not same_day_other and merged:
        counts: dict[str, int] = defaultdict(int)
        for its in supplier_orders.values():
            for i in its:
                counts[i] += 1
        for name, c in sorted(counts.items()):
            share = c / len(supplier_orders)
            if name in seen_items or share < P.USUAL_ITEM_RATIO_IF_NEEDED:
                continue
            rec_line = recommendation.get(name) if recommendation else None
            suggested = rec_line["recommended_qty"] if rec_line else None
            if suggested == 0:
                continue  # 재고로 충분해서 이번엔 안 시켜도 되는 품목
            if share < P.USUAL_ITEM_RATIO and not suggested:
                continue  # 아주 자주 넣던 품목이 아니면, 이번에 필요할 때만 누락으로 본다
            msg = f"{supplier} 발주의 {share:.0%}에 들어가던 {_josa(name, '이')} 빠졌습니다."
            if suggested:
                msg += f" 추천 {_amt(suggested, rec_line['unit'])} 추가를 제안합니다."
                additions[name] = suggested
            add("medium", "usual_item_missing", name, msg, suggested_qty=suggested)

    # 승인한 발주서에 있던 품목이 실제 발주에서 빠짐 (평소 품목 누락으로 이미 알린 것은 빼고)
    flagged = {i["item"] for i in issues if i["type"] == "usual_item_missing"}
    for name, d in sorted((replaced_draft or {}).items()):
        if name in seen_items or name in flagged or d["qty"] <= 0:
            continue
        add(
            "medium",
            "draft_item_missing",
            name,
            f"승인한 발주서에 있던 {_josa(name + ' ' + _amt(d['qty'], d['unit']), '이')} 이번 발주에 없습니다.",
        )

    # 결근·동네 일정으로 줄인 발주서보다 많이 넣음: 줄인 이유를 모르고 평소대로 넣었을 수 있다
    reduced = _reduced_by_usage_change(original_delivery or delivery_date) if replaced_draft else {}
    for name, d in sorted((replaced_draft or {}).items()):
        line = merged.get(name)
        if not line or line["bad_qty"] or name not in reduced or line["qty"] <= d["qty"]:
            continue
        if line.get("unit") and not same_unit(str(line["unit"]), str(d["unit"])):
            continue  # 단위가 다르면 수량 비교가 안 된다 (단위 불일치로 따로 알림)
        less, whys = reduced[name]
        # 기록된 '덜 쓸 양'이 차이의 절반도 못 되면, 발주서가 낮은 건 다른 이유(사장님 판단 등)로 본다
        if less < P.REDUCED_DRAFT_EXPLAINS * (line["qty"] - d["qty"]):
            continue
        add(
            "medium",
            "draft_reduced_overridden",
            name,
            f"승인한 발주서는 {_amt(d['qty'], d['unit'])}인데 이번 발주는 "
            f"{_amt(line['qty'], d['unit'])}입니다. 이 납품분 기간에 덜 쓸 양 "
            f"{_josa(_amt(round(less, 1), d['unit']), '이')} "
            f"({', '.join(whys[:2])}) "
            f"기록돼 있어, 발주서는 그만큼 줄인 수량일 수 있습니다. 그 이유가 그대로면 "
            f"{_josa(_amt(d['qty'], d['unit']), '로')} 고치세요.",
            draft_qty=d["qty"],
        )

    # 같은 거래처의 다른 날 승인 발주서가 남아 있음: 날짜를 옮겨 넣었다면 같은 물건이 두 번 들어온다
    if delivery_date is not None and not replaced_draft:
        others = sorted(
            {
                (lines[0]["delivery_date"], oid)
                for oid, lines in _ledger_orders().items()
                if lines
                and oid != order_id
                and is_draft(oid, lines[0].get("source", ""))
                and lines[0]["supplier"] == supplier
                and lines[0]["delivery_date"] != delivery_date
                # 납품일이 이미 지난 발주서는 받은 것이다: 날짜를 옮긴 게 아니다
                and (ordered_at is None or lines[0]["delivery_date"] >= ordered_at.date())
                and abs((lines[0]["delivery_date"] - delivery_date).days)
                <= P.DRAFT_OTHER_DAY_WINDOW
            }
        )
        if others:
            days = ", ".join(_md(day) for day, _ in others)
            add(
                "medium",
                "draft_other_day",
                None,
                f"{supplier}의 {days} 납품 승인 발주서도 아직 남아 있습니다. 날짜를 옮겨 이번 발주로 "
                "넣은 거라면 그 발주서는 빼야 같은 물건이 두 번 계산되지 않습니다.",
                draft_orders=[oid for _, oid in others],
            )

    terms = _suppliers().get(supplier)

    def price(name: str) -> float:
        name = renames.get(name, name)  # 오타로 보인 품목은 원래 품목 단가로
        return master[name].unit_price if name in master else 0.0

    # 이 발주만으로 최소 주문액에 못 미치면 (같은 날 다른 발주와 합쳐지는 경우는 제외) 알려 둔다
    if terms and terms["min_order"] and not same_day_other:
        order_total = sum(line["qty"] * price(n) for n, line in merged.items())
        if 0 < order_total < terms["min_order"] and _usually_meets_min(
            supplier, history, terms["min_order"]
        ):
            fee = terms["delivery_fee"]
            add(
                "medium",
                "below_min_order",
                None,
                f"발주 금액 {order_total:,.0f}원은 {supplier} 최소 주문액 "
                f"{terms['min_order']:,.0f}원보다 {terms['min_order'] - order_total:,.0f}원 적습니다"
                + (f". 이대로면 배송비 {fee:,.0f}원이 붙습니다." if fee else ".")
                + " 다른 품목과 묶거나 수량을 조정할 수 있습니다.",
                min_order=terms["min_order"],
                delivery_fee=fee,
            )

    # 줄이자는 제안이 최소 주문액을 깨서 배송비가 아낀 돈보다 크면, 고치자고 하지 않는다
    if (
        corrections
        and not additions
        and not renames
        and terms
        and terms["min_order"]
        and all(v is not None and v < merged[n]["qty"] for n, v in corrections.items())
    ):
        before_total = sum(line["qty"] * price(n) for n, line in merged.items())
        after_total = sum(
            (corrections[n] if n in corrections else line["qty"]) * price(n)
            for n, line in merged.items()
        )
        saved = before_total - after_total
        if before_total >= terms["min_order"] > after_total and saved <= terms["delivery_fee"]:
            for i in issues:
                if i["item"] in corrections:
                    i["severity"] = "medium"
                    i["message"] += (
                        f" 다만 줄이면 {supplier} 최소 주문액({terms['min_order']:,.0f}원)에 못 미쳐 "
                        f"배송비 {terms['delivery_fee']:,.0f}원이 붙습니다. 아끼는 돈({saved:,.0f}원)보다 "
                        "커서 그대로 두는 편이 낫습니다."
                    )
            corrections.clear()

    # '0을 하나 더 넣었을 수 있다'(원래 뜻한 수량)와 수정안(매출로 계산한 추천)이 다르면 둘 다 밝힌다
    for i in issues:
        meant, fixed = i.get("typo_qty"), corrections.get(i["item"] or "")
        if (
            i["type"] == "qty_outlier"
            and meant is not None
            and fixed is not None
            and fixed != meant
        ):
            i["message"] += (
                f" 수정안은 매출로 계산한 추천 {_amt(fixed, i['unit'])}이고, "
                f"원래 {_josa(_amt(meant, i['unit']), '을')} 넣으려던 거라면 그 수량으로 고쳐도 됩니다."
            )

    severity_rank = {"high": 0, "medium": 1}
    action_rank = {"수정 요청": 0, "확인 필요": 1, "참고": 2}
    for i in issues:
        requested = i["item"] in corrections or i["item"] in additions or i["item"] in renames
        if i["type"] in P.DATE_KINDS and proposed_delivery:
            i["action"] = "수정 요청"
        elif requested and P._is_request(i["type"], i["severity"]):
            i["action"] = "수정 요청"
        elif (
            i["type"] in P.CONFIRM_KINDS
            or i["type"] in P.REQUEST_KINDS
            or i["type"] in P.DATE_KINDS
            or (i["type"] == "qty_outlier" and P._extreme(i.get("ratio")))
        ):
            i["action"] = "확인 필요"
        else:
            i["action"] = "참고"
    issues.sort(key=lambda i: (action_rank[i["action"]], severity_rank[i["severity"]]))

    # 사장님께 보낼 수정안: 매출 기반으로 수량을 고치고, 빠진 평소 품목을 더하고, 납품일을 바꾼다.
    proposed: list[dict[str, Any]] = []
    for name, line in merged.items():
        new_qty = corrections.get(name)
        fixed_name = renames.get(name, name)
        unit = line.get("unit") or (master[fixed_name].unit if fixed_name in master else "")
        if new_qty == 0:
            continue  # 재고로 충분 → 이 품목은 빼자는 제안
        proposed.append(
            {
                "item": fixed_name,
                "qty": new_qty if new_qty is not None else _clean(line["qty"]),
                "unit": unit,
            }
        )
    for name, q in additions.items():
        proposed.append(
            {"item": name, "qty": q, "unit": master[name].unit if name in master else ""}
        )
    # 수정안을 만들 수 없는 입력: 빈 발주, 0 이하 수량(-1, 0), 못 읽은 수량인데 추천도 0 인 품목.
    # 그대로 수정안을 내면 승인해도 발주서를 만들 수 없거나 '두 망 → 0망' 처럼 엉뚱해진다
    # (확인 필요로만 알린다). 못 읽은 수량은 추천량이 있으면 그 수량을 제안한다.
    invalid_input = not items or any(
        (not corrections.get(name)) if line["bad_qty"] else line["qty"] <= 0
        for name, line in merged.items()
    )
    has_proposal = not invalid_input and (
        bool(additions)
        or bool(renames)
        or any(v is not None for v in corrections.values())
        or proposed_delivery is not None
    )
    min_order_note = None
    if has_proposal and terms and terms["min_order"]:
        total = sum(_num(p["qty"]) * price(p["item"]) for p in proposed)
        if total < terms["min_order"]:
            min_order_note = (
                f"수정안 금액 {total:,.0f}원은 {supplier} 최소 주문액 {terms['min_order']:,.0f}원보다 적습니다"
                + (f" (배송비 {terms['delivery_fee']:,.0f}원)." if terms["delivery_fee"] else ".")
            )

    return {
        "status": (
            "확인 필요"
            if any(i["action"] != "참고" for i in issues)
            else ("참고 사항" if issues else "문제 없음")
        ),
        "order_id": order_id,
        "supplier": supplier,
        "delivery_date": (original_delivery or delivery_date).isoformat()
        if (original_delivery or delivery_date)
        else None,
        "delivery_date_assumed": delivery_assumed,
        **({"stock_warning": stale["message"]} if (stale := stock_age_warning(ordered_at)) else {}),
        "proposed_delivery_date": proposed_delivery.isoformat() if proposed_delivery else None,
        "issues": issues,
        "proposed_items": proposed if has_proposal else None,
        "min_order_note": min_order_note,
        "next_step": (
            "request_order_correction 으로 사장님께 수정안(proposed_items)을 보내 확인받으세요."
            + (
                " delivery_date 는 proposed_delivery_date, original_delivery_date 는 원래 납품일."
                if proposed_delivery
                else ""
            )
            if has_proposal
            else (
                "수정안은 없지만 '확인 필요' 항목을 사장님께 알리세요."
                if any(i["action"] == "확인 필요" for i in issues)
                else (
                    "참고 사항만 있습니다. 수정 요청 없이 짧게 보고만 하세요." if issues else None
                )
            )
        ),
    }
