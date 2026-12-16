"""기능 1 승인 알림: 키워드 한 줄 + 눌러서 보는 상세.

예) [발주 수정 요청] 한빛축산 · 닭 400→70마리 · 치킨무 +60개 · 폐기 위험 · -1,234,000원
"""

from __future__ import annotations

import statistics
from datetime import date
from typing import Any

from restaurant_agent.core.notify import Notification
from restaurant_agent.core.wording import josa as _josa
from restaurant_agent.core.wording import pack_parts as _pack_parts
from restaurant_agent.core.wording import with_unit as _with_unit
from restaurant_agent.features.sales_ordering.tools import (
    _clean,
    _entered_price,
    _items,
    _orders_by_item,
    _try_num,
    same_unit,
)

MAX_CHANGE_KEYWORDS = 2
UNUSUAL_RATIO = 10  # 평소 발주량(최근 중앙값)의 10배 이상이면 숫자를 다시 보게 한다
_BIG_UNITS = ((10**12, "조"), (10**8, "억"))


def _short(name: str) -> str:
    """키워드용 품목 이름: 괄호 설명은 뺀다 (우유식빵(샌드위치용) → 우유식빵)."""
    head = name.split("(")[0].strip()
    return head or name


def _dicts(value: Any) -> list[dict[str, Any]]:
    """품목 목록이 아닌 값(None, 글자, 섞인 목록)이 와도 품목 dict 만 골라낸다."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, dict) and str(v.get("item") or "").strip()]


def _reasons(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(r) for r in value] if isinstance(value, list) else [str(value)]


def _bad_qty(value: Any) -> bool:
    n = _try_num(value)
    return n is None or n <= 0


def _plain(n: float) -> str:
    n = _clean(n)
    return f"{n:,}" if isinstance(n, int) else f"{n:,.2f}".rstrip("0").rstrip(".")


def _compact(n: float) -> str:
    """1억 이상은 억·조로 줄인다 (1000000000000 → 1조, 150000000 → 1.5억)."""
    for size, unit in _BIG_UNITS:
        if abs(n) >= size:
            return f"{_plain(round(n / size, 1))}{unit}"
    return _plain(n)


def _qty(value: Any) -> str:
    n = _try_num(value)
    return str(value) if n is None else _compact(n)


def _qu(value: Any, unit: str) -> str:
    """수량+단위 (160+'30구 판' → '160판(30구)'). 포장 단위는 소수 한 자리까지만."""
    n = _try_num(value)
    if n is not None and _pack_parts(unit) is not None:
        n = round(n, 1)
    return _with_unit(str(value) if n is None else _compact(n), unit)


WEEKDAYS = "월화수목금토일"


def _day(value: Any) -> str:
    """'2026-12-19' → '12/19(토)'. 못 읽으면 그대로."""
    try:
        d = date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return str(value)
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def _short_day(value: Any) -> str:
    """키워드용: '2026-12-19' → '12/19'."""
    try:
        d = date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return str(value)
    return f"{d.month}/{d.day}"


def _ratio(r: float) -> str:
    """배수: 100배 미만은 소수 한 자리 (11.4배), 그 이상은 억·조로 줄인다."""
    return _plain(round(r, 1)) if r < 100 else _compact(round(r))


def _won(x: float) -> str:
    return ("+" if x > 0 else "-" if x < 0 else "") + _compact(abs(x)) + "원"


def _typical(item: str) -> float | None:
    """그 품목 최근 발주 28건의 수량 중앙값 (이력이 없으면 None)."""
    recent = [o["qty"] for o in _orders_by_item().get(item, [])][-28:]
    recent = [q for q in recent if q > 0]
    return statistics.median(recent) if recent else None


def _unusual(items: list[dict[str, Any]]) -> list[str]:
    """평소보다 터무니없이 많은 수량 설명 (예: '닭(10호) 1조마리는 평소 76마리의 1.3e10배')."""
    out = []
    for it in items:
        name, qty = str(it.get("item")), _try_num(it.get("qty"))
        typical = _typical(name)
        if qty and typical and qty >= typical * UNUSUAL_RATIO:
            unit = _unit(name, it.get("unit"))
            out.append(
                f"{_josa(f'{name} {_qu(qty, unit)}', '는')} 평소 {_qu(typical, unit)}의 "
                f"{_ratio(qty / typical)}배"
            )
    return out


def _unit(name: str, given: Any = None) -> str:
    if given:
        return str(given)
    info = _items().get(name)
    return info.unit if info else ""


def _cost(items: list[dict[str, Any]]) -> float | None:
    master = _items()
    total = 0.0
    for it in items:
        info = master.get(str(it.get("item")))
        qty = _try_num(it.get("qty"))
        if info is None or qty is None:
            return None
        if it.get("unit") and not same_unit(it["unit"], info.unit):
            return None  # 단위가 다르면 (4kg 를 4박스로 치는 식) 금액을 셀 수 없다
        total += qty * _entered_price(it, info)
    return total


def _changes(
    original: list[dict[str, Any]], proposed: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    before = {str(i.get("item")): i for i in original}
    after = {str(i.get("item")): i for i in proposed}
    out = []
    for name in list(before) + [n for n in after if n not in before]:
        b, a = before.get(name), after.get(name)
        bq = _try_num(b.get("qty")) if b else 0.0
        aq = _try_num(a.get("qty")) if a else 0.0
        if bq == aq and b and a:
            continue
        unit = _unit(name, (a or b or {}).get("unit"))
        out.append(
            {"item": name, "from": bq, "to": aq, "unit": unit, "raw_from": b and b.get("qty")}
        )
    return out


def _change_keyword(c: dict[str, Any]) -> str:
    name, unit = _short(c["item"]), c["unit"]
    if c["from"] is None:  # 숫자로 못 읽은 수량
        return f"{name} {c['raw_from']}→{_qu(c['to'], unit)}"
    if not c["from"]:
        return f"{name} +{_qu(c['to'], unit)}"
    if not c["to"]:
        return f"{name} 빼기"
    return f"{name} {_qty(c['from'])}→{_qu(c['to'], unit)}"


def _change_line(c: dict[str, Any]) -> str:
    """상세용: '계란(특란): 160판(30구) → 11판(30구)', '쪽파: 1단(500g) → 빼기', '베이컨: 1팩(1kg) 추가'."""
    name, unit = c["item"], c["unit"]
    if c["from"] is None:
        return f"{name}: {c['raw_from']} → {_qu(c['to'] or 0, unit)}"
    if not c["from"]:
        return f"{name}: {_qu(c['to'], unit)} 추가"
    if not c["to"]:
        return f"{name}: {_qu(c['from'], unit)} → 빼기"
    return f"{name}: {_qu(c['from'], unit)} → {_qu(c['to'], unit)}"


def _risk(reasons: list[str], changes: list[dict[str, Any]]) -> str | None:
    text = " ".join(reasons)
    if "폐기" in text:
        return "폐기 위험"
    if "품절" in text or "모자" in text or "부족" in text:
        return "품절 위험"
    if "누락" in text or "빠" in text:
        return "품목 누락"
    if "등록된 품목이 아닙니다" in text:
        return "품목명 수정"  # 오타 품목을 등록된 품목으로 바꾸는 수정 (수량이 줄어든 게 아님)
    if any((c["from"] or 0) > (c["to"] or 0) for c in changes):
        return "과다 발주"
    if changes:
        return "과소 발주"
    return None


def correction_notification(args: dict[str, Any]) -> Notification:
    """request_order_correction 승인 요청 → 알림."""
    supplier = str(args.get("supplier", ""))
    original = _dicts(args.get("original_items"))
    proposed = _dicts(args.get("proposed_items"))
    reasons = _reasons(args.get("reasons"))
    changes = _changes(original, proposed)
    bad = [p for p in proposed if _bad_qty(p.get("qty"))]
    unusual_new = _unusual(proposed)  # 수정안 자체가 이상하면 승인 전에 꼭 봐야 한다
    unusual_old = _unusual(original)  # 원래 입력이 이상한 건 이 수정 요청의 이유

    new_day = str(args.get("delivery_date") or "")
    old_day = str(args.get("original_delivery_date") or "") or new_day
    moved = bool(new_day) and old_day[:10] != new_day[:10]

    keywords = [supplier] if supplier else []
    if moved:
        keywords.append(f"납품 {_short_day(old_day)}→{_short_day(new_day)}")
    keywords += [_change_keyword(c) for c in changes[:MAX_CHANGE_KEYWORDS]]
    if len(changes) > MAX_CHANGE_KEYWORDS:
        keywords[-1] += f" 외 {len(changes) - MAX_CHANGE_KEYWORDS}건"
    if bad or not proposed or unusual_new:
        keywords.insert(1 if supplier else 0, "수량 확인 필요")
    risk = _risk(reasons, changes)
    if risk:
        keywords.append(risk)
    before_cost, after_cost = _cost(original), _cost(proposed)
    if before_cost is not None and after_cost is not None and after_cost != before_cost:
        keywords.append(_won(after_cost - before_cost))

    head = [f"발주번호 {args.get('order_id', '-')}", supplier]
    if new_day:
        head.append(f"납품 {_day(new_day)}")
    lines = [" · ".join(h for h in head if h), "", "바꿀 내용"]
    if moved:
        lines.append(f"  - 납품일: {_day(old_day)} → {_day(new_day)}")
    lines += [f"  - {_change_line(c)}" for c in changes]
    if not changes:
        lines.append("  - 수량은 그대로" if moved else "  - (수량 변화 없음)")
    if reasons:
        lines += ["", "이유"] + [f"  - {r}" for r in reasons]
    if before_cost is not None and after_cost is not None:
        lines += [
            "",
            f"예상 금액: 원래 {_compact(round(before_cost))}원 → 수정 {_compact(round(after_cost))}원 "
            f"({_won(after_cost - before_cost)})",
        ]
    if unusual_old:
        lines += ["", "원래 입력: " + "; ".join(unusual_old) + ". 0을 더 입력했을 수 있습니다."]
    if unusual_new:
        lines += ["", "주의: 수정안 " + "; ".join(unusual_new) + ". 숫자를 다시 확인해 주세요."]
    if bad or not proposed:
        lines += [
            "",
            "주의: 수정안에 수량이 비었거나 0 이하인 품목이 있습니다"
            + (f" ({', '.join(str(p.get('item')) for p in bad)})" if bad else " (품목 없음)")
            + ". 승인해도 발주서는 만들어지지 않습니다.",
        ]
    lines += ["", "승인하면 수정 발주서를 만들고, 거절하면 원래 발주를 그대로 둡니다."]
    return Notification("발주 수정 요청", keywords, "\n".join(lines))


def draft_notification(args: dict[str, Any]) -> Notification:
    """submit_order_draft 승인 요청 → 알림."""
    supplier = str(args.get("supplier", ""))
    items = _dicts(args.get("items"))
    keywords = [supplier] if supplier else []
    if not items:
        keywords.append("품목 없음")
    unusual = _unusual(items)
    if items and (unusual or any(_bad_qty(it.get("qty")) for it in items)):
        keywords.append("수량 확인 필요")
    if items:
        first = _short(str(items[0].get("item", "")))
        keywords.append(first + (f" 외 {len(items) - 1}품목" if len(items) > 1 else ""))
    cost = _cost(items)
    if cost is not None:
        keywords.append(_compact(cost) + "원")
    if args.get("delivery_date"):
        keywords.append(f"납품 {_short_day(args['delivery_date'])}")

    lines = [
        supplier + (f" · 납품 {_day(args['delivery_date'])}" if args.get("delivery_date") else ""),
        "",
    ]
    for it in items:
        name = str(it.get("item", ""))
        lines.append(f"  - {name}: {_qu(it.get('qty'), _unit(name, it.get('unit')))}")
    if cost is not None:
        lines += ["", f"예상 금액: {_compact(round(cost))}원"]
    if unusual:
        lines += ["", "주의: " + "; ".join(unusual) + ". 0을 더 입력했을 수 있습니다."]
    if args.get("note_to_owner"):
        lines += ["", f"참고: {args['note_to_owner']}"]
    if args.get("memo"):
        lines += ["", f"거래처에 전할 말: {args['memo']}"]
    lines += ["", "승인하면 발주서를 만듭니다 (거래처 전송 연동 전)."]
    return Notification("발주서 확정", keywords, "\n".join(lines))


NOTIFIERS = {
    "request_order_correction": correction_notification,
    "submit_order_draft": draft_notification,
}
