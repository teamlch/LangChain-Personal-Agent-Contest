"""결과물: 사장님 승인 후 실행된 행동이 만든 '바로 쓸 수 있는 것'.

실행 기록(RunRecord.deliverables)과 화면의 결과물 카드에 쓴다. 아직 실제 발송 연동이 없으므로
거래처·직원에게 갈 것은 사장님이 복사해 보낼 수 있는 문장으로 만든다.

    {"tool", "kind": alert|order|notice|other, "title", "to", "text", "detail"?, "file"?}
    text   : 복사해서 보낼 본문 (문자·카톡 한 통)
    detail : 원문 (발주서 표 등, 선택)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from restaurant_agent.core.wording import with_unit

WEEKDAYS = "월화수목금토일"


def _parse(output: Any) -> dict[str, Any]:
    if isinstance(output, dict):
        return output
    try:
        value = json.loads(str(output))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _day(text: str) -> str:
    from datetime import date

    try:
        d = date.fromisoformat(str(text)[:10])
    except ValueError:
        return str(text)
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def _qty(it: dict[str, Any]) -> str:
    q = it.get("qty")
    if isinstance(q, float) and q.is_integer():
        q = int(q)
    if isinstance(q, int | float) and not isinstance(q, bool):
        q = f"{q:,}"
    return with_unit(str(q), str(it.get("unit") or ""))  # 11 + '30구 판' → '11판(30구)'


def _order_text(
    store: str, supplier: str, items: list[dict[str, Any]], delivery: str, fixed: bool = False
) -> str:
    lines = [
        f"안녕하세요, {store}입니다." if store else "안녕하세요.",
        "앞서 넣은 발주를 아래 수량으로 고쳐 주세요."
        if fixed
        else f"{supplier} 발주 부탁드립니다.",
    ]
    if delivery:
        lines.append(f"납품: {_day(delivery)}")
    lines += [f"- {it.get('item')} {_qty(it)}" for it in items if isinstance(it, dict)]
    lines.append("감사합니다.")
    return "\n".join(lines)


def _read(path: Any) -> str:
    try:
        return Path(str(path)).read_text(encoding="utf-8")
    except (OSError, TypeError):
        return ""


def build(name: str, args: dict[str, Any], output: Any, store: str = "") -> dict[str, Any] | None:
    """승인되어 실행된 도구 1건 → 결과물. 실패·차단된 결과면 None."""
    result = _parse(output)
    status = str(result.get("status", ""))
    if status in ("error", "blocked", "not_found"):
        return None
    base = {"tool": name}
    if name == "send_owner_alert" or "event_ids" in args and "body" in args:
        return base | {
            "kind": "alert",
            "title": str(args.get("title") or "알림"),
            "to": "사장님",
            "text": str(args.get("body") or ""),
        }
    if "notice" in result:  # 근무표 공지
        week = result.get("week_start", "")
        only = [str(n) for n in result.get("notice_to") or []]  # 긴급 휴무: 바뀐 사람에게만
        if only:
            title = "긴급 근무 변경 공지"
        else:
            title = f"{_day(week)} 주 근무표 공지" if week else "근무표 공지"
        return base | {
            "kind": "notice",
            "title": title,
            "to": ", ".join(only) if only else "직원 단톡방",
            "text": str(result["notice"]),
            "file": result.get("saved_to"),
        }
    if "file" in result and ("items" in args or "proposed_items" in args):
        items = args.get("proposed_items") or args.get("items") or []
        supplier = str(args.get("supplier") or result.get("supplier") or "거래처")
        fixed = "proposed_items" in args
        return base | {
            "kind": "order",
            "title": f"{supplier} {'수정 ' if fixed else ''}발주",
            "to": supplier,
            "text": _order_text(
                store, supplier, items, str(args.get("delivery_date") or ""), fixed
            ),
            "detail": _read(result["file"]),
            "file": result["file"],
        }
    return None
