"""결과물: 사장님 승인 후 실행된 행동이 만든 '바로 쓸 수 있는 것'.

실행 기록(RunRecord.deliverables)과 화면의 결과물 카드에 쓴다. 아직 실제 발송 연동이 없으므로
거래처·직원에게 갈 것은 사장님이 복사해 보낼 수 있는 문장으로 만든다.

    {"tool", "kind": alert|order|notice|call, "title", "to", "text", "detail"?, "file"?}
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


def build_all(
    name: str, args: dict[str, Any], output: Any, store: str = ""
) -> list[dict[str, Any]]:
    """승인되어 실행된 도구 1건 → 결과물 목록. 한 번에 여러 거래처 발주서를 만드는 도구도 있다."""
    result = _parse(output)
    status = str(result.get("status", ""))
    if status in ("error", "blocked", "not_found"):
        return []
    if (
        name == "apply_absence_order_cut"
    ):  # 매장 트윈: 결근 날 줄인 발주서(거래처별) + 못 줄인 재료 알림
        out = [
            {
                "tool": name,
                "kind": "order",
                "title": f"{f.get('supplier', '거래처')} {'수정 ' if f.get('correction_of') else ''}발주",
                "to": str(f.get("supplier") or "거래처"),
                "text": _order_text(
                    store,
                    str(f.get("supplier") or "거래처"),
                    f.get("items") or [],
                    str(f.get("delivery_date") or ""),
                    bool(f.get("correction_of")),
                ),
                "detail": _read(f.get("file")),
                "file": f.get("file"),
            }
            for f in (result.get("corrections") or []) + (result.get("drafts") or [])
            if isinstance(f, dict) and f.get("file")
        ]
        alert = result.get("owner_alert")
        if isinstance(alert, dict):
            out.append(
                {
                    "tool": name,
                    "kind": "alert",
                    "title": str(alert.get("title") or "알림"),
                    "to": "사장님",
                    "text": str(alert.get("body") or ""),
                }
            )
        return out
    if name == "revert_absence_order_cut" and result.get("add_back"):
        # 매장 트윈: 결근 취소 → 줄였던 수량만큼 거래처별 추가 발주
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in result["add_back"]:
            if isinstance(c, dict) and c.get("qty"):
                key = (str(c.get("supplier") or "거래처"), str(c.get("delivery_date") or ""))
                groups.setdefault(key, []).append(c)
        detail = _read(result.get("file"))
        return [
            {
                "tool": name,
                "kind": "order",
                "title": f"{supplier} 추가 발주 (결근 취소)",
                "to": supplier,
                "text": _order_text(store, supplier, items, delivery),
                "detail": detail,
                "file": result.get("file"),
            }
            for (supplier, delivery), items in groups.items()
        ]
    if name == "request_on_call_staff" and result.get("requests"):  # 매장 트윈: 일용직 호출
        lines = [
            f"안녕하세요, {store}입니다." if store else "안녕하세요.",
            "아래 시간에 일해 주실 분을 구합니다.",
        ]
        # 바깥 업체로 가는 문장이라 직원 번호·내부 메모('대타 E10 또는 …')는 빼고 칸만 쓴다
        lines += [
            f"- {str(r).removeprefix('[대타 요청] ').split(' — ')[0]} 1명"
            for r in result["requests"]
        ]
        cost = result.get("cost_krw")
        text = "\n".join(lines)
        return [
            {
                "tool": name,
                "kind": "call",
                "title": "일용직 호출 요청",
                "to": "단기 인력 업체·앱",
                "text": text,
                "detail": f"예상 비용 약 {cost:,}원" if isinstance(cost, int | float) else "",
                "file": result.get("file"),
            }
        ]
    one = _build_one(name, args, result, store)
    return [one] if one else []


def build(name: str, args: dict[str, Any], output: Any, store: str = "") -> dict[str, Any] | None:
    """승인되어 실행된 도구 1건 → 첫 결과물 (없으면 None)."""
    made = build_all(name, args, output, store)
    return made[0] if made else None


def _build_one(
    name: str, args: dict[str, Any], result: dict[str, Any], store: str
) -> dict[str, Any] | None:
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
