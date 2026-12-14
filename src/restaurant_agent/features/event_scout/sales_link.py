"""가상 매출 데이터 연계 (읽기 전용).

매출 데이터의 주인은 기능 1(sales_ordering)이다. 이 모듈은 그 파일을 **읽기만** 하고,
sales_ordering 의 코드·데이터는 고치지 않는다 (브랜치 충돌 방지).
기능 1이 열 이름이나 형식을 바꿔도 견디도록 열을 이름 후보로 찾고, 없는 정보는 없는 대로 쓴다.

읽는 파일: .env SALES_DATA_PATH (쉼표로 여러 개, 글롭 가능)
           > 프로필 preferences.sales_data_path (매장마다 다른 매출 파일)
           > 기본 data/examples/sales_ordering/sales*.csv

알아듣는 열 (대소문자·공백 무시, 한글 가능)
  날짜   date, sale_date, sold_at, ordered_at, datetime, 일자, 날짜, 판매일
  금액   amount, sales, revenue, total, 실매출, 매출, 금액, 판매금액, 총매출   (없으면 qty × unit_price)
  상태   status, 주문상태 — 취소·환불 행은 빼고 센다
  수량   qty, quantity, count, 수량       단가  unit_price, price, 단가
  채널   channel, order_type, type, 주문유형, 채널, 구분
         값: 배달/delivery/배민/쿠팡이츠/요기요 → 배달, 홀/매장/내방/포장/dine_in/takeout → 내방
  메뉴   menu, item, product, 메뉴, 품목

쓰임
  - 배달/내방 매출 비중(channel_mix): 채널 열이 있으면 실제 데이터로 (프로필 값보다 우선)
  - 요일별 평소 매출: 증감(%)을 '약 얼마'로 바꿔 사장님이 바로 감 잡게
  - 지난 이벤트 날의 실제 증감: 예측과 비교해 다음 예측을 보정 (판단 정확도)
"""

from __future__ import annotations

import csv
import glob
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from restaurant_agent.core.config import PROJECT_ROOT

DEFAULT_PATHS = "data/examples/sales_ordering/sales*.csv"

_ALIASES = {
    "date": (
        "date",
        "sale_date",
        "sold_at",
        "ordered_at",
        "order_date",
        "datetime",
        "일자",
        "날짜",
        "판매일",
        "주문일",
    ),
    "amount": (
        "net_sales",
        "amount",
        "sales",
        "revenue",
        "total",
        "실매출",
        "매출",
        "금액",
        "판매금액",
        "매출액",
        "결제금액",
        "총매출",
    ),
    "status": ("status", "order_status", "주문상태", "상태"),
    "qty": ("qty", "quantity", "count", "수량"),
    "unit_price": ("unit_price", "price", "단가", "가격"),
    "channel": ("channel", "order_type", "type", "주문유형", "채널", "구분", "주문채널"),
    "menu": ("menu", "item", "product", "menu_name", "메뉴", "품목", "상품"),
}
_VOID = ("취소", "환불", "cancel", "refund", "void")
_DELIVERY = ("배달", "delivery", "배민", "쿠팡", "요기요", "땡겨요")
_DINE_IN = ("홀", "매장", "내방", "포장", "dine", "takeout", "take-out", "pickup", "방문")
WEEKDAYS = "월화수목금토일"


def _norm(s: str) -> str:
    return s.strip().lower().replace(" ", "").replace("-", "_")


def _find(header: list[str], key: str) -> str | None:
    by_norm = {_norm(h): h for h in header}
    return next((by_norm[a] for a in map(_norm, _ALIASES[key]) if a in by_norm), None)


def _channel(value: str) -> str | None:
    v = value.strip().lower()
    if any(k in v for k in _DELIVERY):
        return "delivery"
    if any(k in v for k in _DINE_IN):
        return "dine_in"
    return None


def _num(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "").replace("원", "").strip())
    except ValueError:
        return None


def _date(value: str) -> date | None:
    v = value.strip()
    for parse in (date.fromisoformat, lambda s: datetime.fromisoformat(s).date()):
        try:
            return parse(v[:10] if len(v) >= 10 else v)
        except ValueError:
            continue
    try:
        return datetime.strptime(v.replace(".", "-").replace("/", "-")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


@dataclass
class SalesDay:
    day: date
    total: float = 0.0
    delivery: float = 0.0
    dine_in: float = 0.0
    menus: dict[str, float] = field(default_factory=dict)
    basis: str = ""  # baseline 의 근거: same_weekday(같은 요일) / all_days(요일 기록 부족 → 전체)


@dataclass
class SalesHistory:
    days: dict[date, SalesDay]
    has_channel: bool
    sources: list[str]
    skipped_rows: int = 0

    # ---- 읽기 ------------------------------------------------------------------

    @classmethod
    def load(cls, spec: str | None = None, fallback: str | None = None) -> SalesHistory | None:
        """매출 파일을 읽는다. 파일이 없거나 날짜·금액을 못 찾으면 None (연계 없이 동작).

        경로 우선순위: spec > .env SALES_DATA_PATH > fallback(프로필 preferences.sales_data_path) > 기본값
        """
        spec = (
            spec
            if spec is not None
            else os.getenv("SALES_DATA_PATH", "").strip()
            or (fallback or "").strip()
            or DEFAULT_PATHS
        )
        paths: list[str] = []
        for part in (p.strip() for p in spec.split(",") if p.strip()):
            full = part if os.path.isabs(part) else str(PROJECT_ROOT / part)
            paths += sorted(glob.glob(full)) or ([full] if Path(full).exists() else [])
        days: dict[date, SalesDay] = {}
        has_channel, used, skipped = False, [], 0
        for path in dict.fromkeys(paths):
            got = _read_csv(Path(path), days)
            if got is None:
                continue
            used.append(path)
            has_channel |= got[0]
            skipped += got[1]
        if not days:
            return None
        return cls(
            days=dict(sorted(days.items())),
            has_channel=has_channel,
            sources=used,
            skipped_rows=skipped,
        )

    # ---- 통계 ------------------------------------------------------------------

    @property
    def first_day(self) -> date:
        return next(iter(self.days))

    @property
    def last_day(self) -> date:
        return next(reversed(self.days))

    def channel_mix(self) -> dict[str, float] | None:
        """매출 중 배달/내방 비중. 채널 정보가 없으면 None."""
        if not self.has_channel:
            return None
        d = sum(s.delivery for s in self.days.values())
        i = sum(s.dine_in for s in self.days.values())
        if d + i <= 0:
            return None
        return {"delivery": round(d / (d + i), 3), "dine_in": round(i / (d + i), 3)}

    def baseline(
        self, day: date, exclude: set[date] | None = None, weeks: int = 6
    ) -> SalesDay | None:
        """그 요일의 평소 매출 (직전 weeks 주 같은 요일 중앙값). 이벤트 날(exclude)은 뺀다.

        같은 요일 기록이 2개 미만이면 전체 날의 중앙값으로 대신한다.
        """
        exclude = exclude or set()
        same = [
            self.days[d]
            for w in range(1, weeks + 1)
            if (d := day - timedelta(weeks=w)) in self.days and d not in exclude
        ]
        basis = "same_weekday"
        if len(same) < 2:
            basis = "all_days"
            same = [s for d, s in self.days.items() if d != day and d not in exclude]
        if not same:
            return None

        def med(attr: str) -> float:
            return statistics.median(getattr(s, attr) for s in same)

        return SalesDay(
            day, total=med("total"), delivery=med("delivery"), dine_in=med("dine_in"), basis=basis
        )

    def uplift(self, day: date, exclude: set[date] | None = None) -> dict[str, float | None] | None:
        """그날 실제 매출이 평소보다 몇 % 달랐는지. 그날 기록이 없으면 None."""
        actual = self.days.get(day)
        base = self.baseline(day, exclude=(exclude or set()) | {day})
        if not actual or not base:
            return None

        def pct(a: float, b: float) -> float | None:
            return round((a - b) / b * 100, 1) if b > 0 else None

        return {
            "total": pct(actual.total, base.total),
            "delivery": pct(actual.delivery, base.delivery) if self.has_channel else None,
            "dine_in": pct(actual.dine_in, base.dine_in) if self.has_channel else None,
        }

    def top_menus(self, n: int = 3) -> list[str]:
        totals: dict[str, float] = defaultdict(float)
        for s in self.days.values():
            for m, v in s.menus.items():
                totals[m] += v
        return [m for m, _ in sorted(totals.items(), key=lambda x: -x[1])[:n]]

    def summary(self) -> dict:
        return {
            "period": f"{self.first_day} ~ {self.last_day}",
            "days": len(self.days),
            "has_channel": self.has_channel,
            "channel_mix": self.channel_mix(),
            "avg_daily_sales": round(statistics.mean(s.total for s in self.days.values())),
            "top_menus": self.top_menus(),
            "sources": [os.path.relpath(p, PROJECT_ROOT) for p in self.sources],
            "skipped_rows": self.skipped_rows,
        }


def _read_csv(path: Path, days: dict[date, SalesDay]) -> tuple[bool, int] | None:
    """한 파일을 days 에 더한다. (채널 열 있음, 건너뛴 행 수) 또는 못 읽으면 None."""
    try:
        f = path.open(encoding="utf-8-sig", newline="")
    except OSError:
        return None
    with f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        col = {k: _find(header, k) for k in _ALIASES}
        if not col["date"] or not (col["amount"] or (col["qty"] and col["unit_price"])):
            return None
        skipped = 0
        for row in reader:
            if col["status"] and any(v in (row.get(col["status"]) or "").lower() for v in _VOID):
                skipped += 1  # 취소·환불 주문은 매출이 아니다
                continue
            d = _date(row.get(col["date"]) or "")
            amount = _num(row.get(col["amount"])) if col["amount"] else None
            if amount is None and col["qty"] and col["unit_price"]:
                q, p = _num(row.get(col["qty"])), _num(row.get(col["unit_price"]))
                amount = q * p if q is not None and p is not None else None
            if d is None or amount is None:
                skipped += 1
                continue
            s = days.setdefault(d, SalesDay(d))
            s.total += amount
            ch = _channel(row.get(col["channel"]) or "") if col["channel"] else None
            if ch == "delivery":
                s.delivery += amount
            elif ch == "dine_in":
                s.dine_in += amount
            if col["menu"] and (m := (row.get(col["menu"]) or "").strip()):
                s.menus[m] = s.menus.get(m, 0) + amount
        return col["channel"] is not None, skipped


def won(amount: float) -> str:
    """1234567 → '약 123만원'"""
    a = abs(amount)
    if a >= 10_000:
        return f"약 {round(a / 10_000):,}만원"
    return f"약 {round(a, -2):,.0f}원"
