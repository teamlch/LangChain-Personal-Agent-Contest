"""기능 1 발주서 파일: 발주서 번호와 마크다운 파일."""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from restaurant_agent.core.wording import amount as _amt  # 수량+단위 ('160판(30구)')
from restaurant_agent.features.sales_ordering import policy as P
from restaurant_agent.features.sales_ordering.data import (
    ItemInfo,
    _clean,
    _d,
    _items,
    _md,
    _try_num,
    drafts_dir,
)


def _day_text(value: Any) -> str:
    """'2026-12-17' → '12/17(목)'. 못 읽으면 그대로."""
    try:
        return _md(_d(value))
    except (ValueError, TypeError):
        return str(value)


def _entered_price(it: dict[str, Any], info: ItemInfo | None) -> float:
    """발주에 적힌 단가가 평소 단가 ±15% 안이면 그 값, 아니면(오타 의심·없음) 평소 단가."""
    base = info.unit_price if info else 0.0
    given = _try_num(it.get("unit_price"))
    if given and given > 0 and (not base or abs(given - base) / base < P.PRICE_CHANGE_ALERT):
        return given
    return base


_STAMP_LOCK = threading.Lock()
_last_stamp: datetime | None = None


def _draft_stamp() -> str:
    """발주서 파일·번호용 시각. 같은 순간에 여러 발주서를 만들어도(모델이 도구를 동시에 부름) 번호가 겹치지 않게
    앞 번호보다 늘 1마이크로초 이상 뒤로 잡는다. 번호가 겹치면 한 거래처 발주서를 대체할 때 다른 거래처 것까지
    같은 번호로 처리된다."""
    global _last_stamp
    with _STAMP_LOCK:
        now = datetime.now()
        if _last_stamp is not None and now <= _last_stamp:
            now = _last_stamp + timedelta(microseconds=1)
        _last_stamp = now
    return now.strftime("%Y%m%d-%H%M%S-%f")


def _write_order_file(
    title: str,
    supplier: str,
    items: list[dict[str, Any]],
    delivery_date: str,
    memo: str,
) -> tuple[Path, float, list[str]]:
    master = _items()
    if not items:
        raise ValueError("품목이 하나도 없어 발주서를 만들지 않았습니다.")
    bad = [
        f"{it.get('item') if isinstance(it, dict) else it}: '{it.get('qty') if isinstance(it, dict) else '?'}'"
        for it in items
        if not isinstance(it, dict)
        or not str(it.get("item") or "").strip()
        or (_try_num(it.get("qty")) or 0) <= 0
    ]
    if bad:
        raise ValueError(
            "품목명이나 수량이 올바르지 않아 발주서를 만들지 않았습니다: " + ", ".join(bad)
        )
    lines, total, warnings = [], 0.0, []
    for it in items:
        name = str(it.get("item", "")).strip()
        qty = _try_num(it.get("qty")) or 0.0
        info = master.get(name)
        if info is None:
            warnings.append(f"{name}: 등록되지 않은 품목이라 단가를 몰라 금액이 0원입니다.")
        unit = it.get("unit") or (info.unit if info else "")
        price = _entered_price(it, info)
        total += qty * price
        lines.append(f"| {name} | {_amt(qty, unit)} | {_clean(price):,} | {round(qty * price):,} |")

    out_dir = drafts_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = _draft_stamp()
    safe_supplier = re.sub(r"[^\w가-힣-]", "_", supplier)
    path = out_dir / f"{stamp}_{safe_supplier}.md"
    path.write_text(
        "\n".join(
            [
                title,
                "",
                f"- 납품 희망일: {_day_text(delivery_date) if delivery_date else '(미지정)'}",
                f"- 작성: {datetime.now():%Y-%m-%d %H:%M}",
                "",
                "| 품목 | 수량 | 단가 | 금액 |",
                "|------|-----:|-----:|-----:|",
                *lines,
                "",
                f"**합계: {round(total):,}원**",
                *([f"\n전달 사항:\n{memo}"] if memo else []),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path, total, warnings
