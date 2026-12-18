"""기능 1 발주 기록: CSV 발주 이력 + 발주 장부(order_ledger.jsonl) + 소진 보정(usage_adjustments.jsonl)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from restaurant_agent.features.sales_ordering.data import (
    _LEDGER_LOCK,
    _cached_by_data,
    _clean,
    _d,
    _dt,
    _inventory,
    _items,
    _num,
    _parse_rows,
    _try_num,
    drafts_dir,
    ledger_path,
    note_ledger_write,
    order_deadline,
)


@_cached_by_data
def _orders() -> list[dict[str, Any]]:
    rows = _parse_rows(
        "orders.csv",
        lambda r: {
            "order_id": r["order_id"],
            "order_date": _d(r["order_date"]),
            "delivery_date": _d(r["delivery_date"]),
            "supplier": r["supplier"],
            "item": r["item"],
            "qty": _num(r["qty"]),
            "unit": r["unit"],
            "unit_price": _num(r["unit_price"]),
            "ordered_at": _ordered_at(r),
        },
    )
    ledger = _ledger_orders()
    if ledger:  # 장부에 있는 발주번호는 장부 내용으로 (수정 발주가 원래 발주를 대체)
        rows = [r for r in rows if r["order_id"] not in ledger] + [
            line for lines in ledger.values() for line in lines
        ]
    # '직전 단가', '최근 발주' 가 CSV 줄 순서에 좌우되지 않게 날짜순 정렬
    return sorted(rows, key=lambda o: (o["order_date"], o["delivery_date"], o["order_id"]))


def existing_orders(supplier: str, delivery_date: str | date) -> list[dict[str, Any]]:
    """그 거래처·납품일에 이미 들어간 발주 (실제 발주·승인한 발주서·수정 발주, 대신 처리된 것 제외).

    다른 기능이 '이미 넣은 발주를 고칠지'를 정할 때 쓴다 (예: 매장 트윈이 결근으로 발주를 줄일 때).
    돌려주는 것: [{order_id, source('' 실제 발주 | draft | correction), items:[{item, qty, unit}]}], 늦게 넣은 순.
    """
    day = _d(delivery_date) if isinstance(delivery_date, str) else delivery_date
    by_id: dict[str, dict[str, Any]] = {}
    for o in _orders():
        if o["supplier"] != supplier or o["delivery_date"] != day:
            continue
        rec = by_id.setdefault(
            o["order_id"],
            {"order_id": o["order_id"], "source": o.get("source", ""), "items": []},
        )
        rec["items"].append({"item": o["item"], "qty": _clean(o["qty"]), "unit": o["unit"]})
    return list(by_id.values())[::-1]


CALENDAR_KEY_PREFIX = "calendar|"


def _recorded_adjustments() -> dict[str, dict[str, Any]]:
    """기록된 소진 보정: key → 마지막 기록."""
    path = usage_adjustments_path()
    latest: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return latest
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(raw)
            latest[str(rec["key"])] = rec
        except (ValueError, KeyError, TypeError):
            continue
    return latest


def _ledger_orders() -> dict[str, list[dict[str, Any]]]:
    """장부의 발주번호 → 발주 줄들 (마지막 기록 기준). 빈 품목 목록은 취소."""
    path = ledger_path()
    if not path.exists():
        return {}
    master = _items()
    latest: dict[str, dict[str, Any]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(raw)
            latest[str(rec["order_id"])] = rec
        except (ValueError, KeyError, TypeError):
            continue  # 깨진 줄은 건너뛴다
    out: dict[str, list[dict[str, Any]]] = {}
    for oid, rec in latest.items():
        try:
            order_date = _d(rec["order_date"])
            delivery = _d(rec["delivery_date"])
        except (KeyError, ValueError):
            continue
        ordered_at = None
        if rec.get("ordered_at"):
            try:
                ordered_at = _dt(rec["ordered_at"])
            except ValueError:
                pass
        lines = []
        for it in rec.get("items") or []:
            name = str(it.get("item") or "").strip()
            qty = _try_num(it.get("qty"))
            if not name or qty is None or qty <= 0:
                continue
            info = master.get(name)
            price = _try_num(it.get("unit_price")) or (info.unit_price if info else 0.0)
            lines.append(
                {
                    "order_id": oid,
                    "order_date": order_date,
                    "delivery_date": delivery,
                    "supplier": str(rec.get("supplier") or ""),
                    "item": name,
                    "qty": qty,
                    "unit": str(it.get("unit") or (info.unit if info else "")),
                    "unit_price": price,
                    "ordered_at": ordered_at,
                    "source": rec.get("source", ""),
                }
            )
        out[oid] = lines
    return out


def record_order(
    order_id: str,
    supplier: str,
    delivery_date: str | date | None,
    items: list[dict[str, Any]],
    source: str,
    ordered_at: datetime | None = None,
) -> None:
    """발주 장부에 한 건을 적는다 (source: placed=사장님 입력, draft=발주서, correction=수정 발주)."""
    if not delivery_date:
        return
    day = (ordered_at.date() if ordered_at else None) or _inventory()[0] or date.today()
    rec = {
        "order_id": order_id,
        "supplier": supplier,
        "order_date": day.isoformat(),
        "delivery_date": str(delivery_date)[:10],
        "ordered_at": ordered_at.isoformat() if ordered_at else None,
        "items": [
            {k: it.get(k) for k in ("item", "qty", "unit", "unit_price") if k in it}
            for it in items
            if isinstance(it, dict)
        ],
        "source": source,
    }
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LEDGER_LOCK, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        note_ledger_write()


def is_draft(order_id: str, source: str) -> bool:
    """비서가 만든 발주서인가: 승인한 발주서, 또는 그 발주서를 고친 수정 발주 (번호가 DRAFT- 그대로).

    사장님이 실제로 넣은 발주(placed)나 그 발주를 고친 수정 발주(PO 번호)는 아니다.
    """
    return source == "draft" or (source == "correction" and str(order_id).startswith("DRAFT-"))


def replace_drafts(
    supplier: str, delivery_date: date, by_order_id: str
) -> dict[str, dict[str, Any]]:
    """사장님이 실제로 넣은 발주가 같은 거래처·같은 납품일의 승인한 발주서를 대신한다.

    발주서는 거래처에 자동으로 가지 않는다 (사장님이 보고 직접 넣는다). 그래서 그 뒤에 들어온
    실제 발주가 곧 그 발주서다: 둘을 함께 세면 같은 물건이 두 번 들어오는 것으로 보여
    (중복·재고 과다 오경보, 누락 검사 건너뜀) 판단이 틀어진다.
    대신한 발주서들은 장부에서 지우고(빈 품목 기록), 발주서에 있던 품목 → 수량·단위를 돌려준다.
    """
    replaced: dict[str, dict[str, Any]] = {}
    for oid, lines in _ledger_orders().items():
        if not lines or not is_draft(oid, lines[0].get("source", "")) or oid == by_order_id:
            continue
        if lines[0]["supplier"] != supplier or lines[0]["delivery_date"] != delivery_date:
            continue
        for line in lines:
            got = replaced.setdefault(line["item"], {"qty": 0.0, "unit": line["unit"]})
            got["qty"] += line["qty"]
        record_order(oid, supplier, delivery_date.isoformat(), [], f"replaced_by:{by_order_id}")
    return replaced


def _truncate_ledger(size: int) -> None:
    """장부를 size 바이트 길이로 되돌린다 (그 뒤에 적은 기록을 취소)."""
    path = ledger_path()
    with _LEDGER_LOCK:
        if not path.exists() or path.stat().st_size <= size:
            return
        with path.open("r+b") as f:
            f.truncate(size)
        note_ledger_write()


def reset_order_ledger() -> dict[str, int]:
    """장부와 소진 보정을 비운다 (이벤트 재생·데모를 처음부터 다시 할 때). 지운 기록 수를 돌려준다.

    비우지 않으면 앞 판에서 승인한 발주서가 '이미 넣은 발주'로 남아 다음 판의 추천·검사가 달라진다.
    발주서 파일(.md)은 판단에 쓰지 않으므로 그대로 둔다.
    """

    def lines(path: Path) -> int:
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    with _LEDGER_LOCK:
        cleared = {
            "ledger": lines(ledger_path()),
            "usage_adjustments": lines(usage_adjustments_path()),
        }
        ledger_path().unlink(missing_ok=True)
        usage_adjustments_path().unlink(missing_ok=True)
        note_ledger_write()
    return cleared


# ---- 소진 보정: 다른 기능이 '그날 이 재료는 평소보다 덜(더) 쓴다'를 알려 두는 곳 -------------------


def usage_adjustments_path() -> Path:
    return drafts_dir() / "usage_adjustments.jsonl"


def record_usage_adjustment(
    key: str, day: str | date, less_usage: dict[str, float], reason: str
) -> None:
    """그날 품목별로 평소 예측보다 덜 쓸 양을 기록한다 (예: 직원 결근으로 놓칠 매출만큼).

    기능 1 매출 마감 추천(recommend_order)과 발주 검사가 그날 예상 소진에서 이만큼 빼고 계산한다.
    key 가 같으면 마지막 기록이 이긴다 (같은 결근을 다시 적용해도 두 번 빼지 않음).
    빈 less_usage 로 기록하면 그 key 의 보정을 취소한다. 음수는 '더 쓸 양' (동네 일정으로 손님이 느는 날).
    reason 은 사장님 보고에 날짜 뒤에 붙어 나오므로 직원 이름 없이 상황만 적는다 ('직원 결근으로 일손 부족').
    """
    rec = {
        "key": str(key),
        "day": (_d(day) if isinstance(day, str) else day).isoformat(),
        # 음수는 '더 쓸 양' (예: 동네 일정으로 손님이 느는 날)
        "less_usage": {str(k): float(v) for k, v in less_usage.items() if float(v) != 0},
        "reason": str(reason),
    }
    path = usage_adjustments_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


UsageChange = tuple[str, date, dict[str, float], str]  # (key, 날짜, 품목별 덜 쓸 양, 사유)


def _usage_adjustments(
    extra: UsageChange | None = None,
) -> dict[tuple[date, str], list[tuple[float, str]]]:
    """(날짜, 품목) → [(덜 쓸 양, 사유)]. key 별 마지막 기록만.

    extra: 아직 기록하지 않은 보정 (미리보기). 같은 key 의 기록은 이것으로 바꿔 친다 (두 번 빼지 않음).
    """
    path = usage_adjustments_path()
    latest: dict[str, dict[str, Any]] = {}
    if extra is not None:
        key, day, less, reason = extra
        latest[str(key)] = {
            "key": key,
            "day": day.isoformat(),
            "less_usage": less,
            "reason": reason,
        }
    if not path.exists():
        return _adjustment_table(latest)
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(raw)
            if extra is None or str(rec["key"]) != str(extra[0]):
                latest[str(rec["key"])] = rec
        except (ValueError, KeyError, TypeError):
            continue
    return _adjustment_table(latest)


def _adjustment_table(
    latest: dict[str, dict[str, Any]],
) -> dict[tuple[date, str], list[tuple[float, str]]]:
    out: dict[tuple[date, str], list[tuple[float, str]]] = defaultdict(list)
    for rec in latest.values():
        try:
            day = _d(rec["day"])
            for item, qty in (rec.get("less_usage") or {}).items():
                if float(qty) != 0:
                    out[(day, str(item))].append((float(qty), str(rec.get("reason") or "")))
        except (KeyError, ValueError, TypeError):
            continue
    return out


def _ordered_at(r: dict[str, str]) -> datetime | None:
    """선택 열 ordered_at: 'HH:MM' (발주일 기준) 또는 ISO 시각. 없거나 못 읽으면 None."""
    text = (r.get("ordered_at") or "").strip()
    if not text:
        return None
    try:
        if len(text) <= 5:
            hh, mm = text.split(":")
            day = _d(r["order_date"])
            return datetime(day.year, day.month, day.day, int(hh), int(mm))
        return _dt(text)
    except ValueError:
        return None


def late_orders_accepted(supplier: str, before: date | None = None) -> int:
    """과거에 주문 마감 뒤에 넣었는데도 그 납품일로 잡힌 발주서 수 (거래처가 늦은 주문을 받아주는지)."""
    late: set[str] = set()
    for o in _orders():
        if o["supplier"] != supplier or o["ordered_at"] is None or o.get("source"):
            continue  # 장부의 새 발주는 거래처가 받았는지 아직 모른다
        if before is not None and o["order_date"] >= before:
            continue
        deadline = order_deadline(supplier, o["delivery_date"])
        if deadline is not None and o["ordered_at"] > deadline:
            late.add(o["order_id"])
    return len(late)


@_cached_by_data
def _orders_by_item() -> dict[str, list[dict[str, Any]]]:
    """품목 → 발주 이력 (날짜순). 품목마다 전체 이력을 훑지 않도록."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in _orders():
        out[o["item"]].append(o)
    return dict(out)
