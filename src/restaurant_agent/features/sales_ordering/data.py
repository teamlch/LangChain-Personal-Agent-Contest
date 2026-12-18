"""기능 1 데이터: CSV 읽기·캐시, 날짜·숫자·단위 해석, 품목·거래처·매출·재고.

데이터 (기본: data/examples/sales_ordering/, 환경변수 SALES_ORDERING_DATA_DIR 로 변경)
  sales.csv      date,menu,qty,unit_price,amount          일별·메뉴별 매출
  orders.csv     order_id,order_date,delivery_date,...    발주 이력 (한 줄 = 발주 품목 1개)
  items.csv      item,unit,supplier,unit_price,shelf_life_days,order_cycle_days,pack_size
                 [,delivery_days]  선택: 거래처 배송 요일 (예: "화,수,목,금,토")
                 [,daily_loss]     선택: 영업일 하루 평균 장부 외 손실 (폐기 + 실사 재고 차이)
  suppliers.csv  선택: supplier,min_order,delivery_fee[,lead_days,order_cutoff]
                 거래처 최소 주문액(원)·미달 시 배송비(원)·리드타임(일)·주문 마감(HH:MM)
  lost_sales.csv 선택: date,menu,qty   품절로 못 판 수량 (팔렸어야 할 수요라 예측에 더한다)
  orders.csv 의 선택 열 ordered_at (HH:MM 또는 ISO): 거래처가 마감 뒤 주문도 받아 왔는지 보는 데 쓴다
  recipes.csv    menu,item,qty_per_menu                   메뉴 1개당 식자재 소요량 (BOM)
  inventory.csv  as_of,item,on_hand,unit                  마감 재고

"오늘"은 시스템 시계가 아니라 데이터의 마지막 매출일(재고 기준일)이다. 이벤트 재생과 맞추기 위함.
"""

from __future__ import annotations

import csv
import functools
import math
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from restaurant_agent.core.config import PROJECT_ROOT

WEEKDAYS = "월화수목금토일"
MAX_HISTORY_DAYS = 62


# ---- 데이터 로딩 ---------------------------------------------------------------


def data_dir() -> Path:
    env = os.getenv("SALES_ORDERING_DATA_DIR")
    return Path(env) if env else PROJECT_ROOT / "data" / "examples" / "sales_ordering"


def drafts_dir() -> Path:
    env = os.getenv("ORDER_DRAFTS_DIR")
    return Path(env) if env else PROJECT_ROOT / "runs" / "order_drafts"


DATA_FILES = (
    "items.csv",
    "sales.csv",
    "orders.csv",
    "inventory.csv",
    "recipes.csv",
    "suppliers.csv",
    "lost_sales.csv",
)


def ledger_path() -> Path:
    """발주 장부: 데이터(orders.csv) 뒤에 들어온 발주를 쌓는 파일.

    사장님이 넣은 발주(검사한 것), 승인된 발주서, 승인된 수정 발주가 여기 남아 다음 판단
    (납품일 재고, 같은 납품일 중복, 평소 품목 누락)에 반영된다. 같은 발주번호는 마지막 기록이 이긴다.
    """
    return drafts_dir() / "order_ledger.jsonl"


# 이 프로그램이 장부에 쓴 횟수. 파일의 (수정 시각, 크기)는 Windows 에서 방금 쓴 직후 가끔 옛 값으로
# 읽혀(200번에 6번꼴) 방금 승인한 발주서를 못 보는 일이 있었다. 직접 쓴 것은 이 숫자로 바로 알아챈다.
_LEDGER_WRITES = 0
# 발주 장부 쓰기·되돌리기를 한 번에 하나씩 (웹에서는 실행마다 스레드가 달라 동시에 쓸 수 있다).
# 발주 확인이 실패해 장부를 잘라 되돌릴 때, 그 사이 다른 실행이 적은 기록까지 지우지 않게 한다.
_LEDGER_LOCK = threading.RLock()


def note_ledger_write() -> None:
    """장부·소진 보정 파일에 쓴 뒤 부른다: 캐시가 (수정 시각, 크기)를 기다리지 않고 바로 다시 읽게."""
    global _LEDGER_WRITES
    _LEDGER_WRITES += 1


def _data_signature() -> tuple[Any, ...]:
    """데이터 폴더와 파일들의 (수정 시각, 크기). 파일이 바뀌면 값이 달라져 캐시가 무효화된다."""
    root = data_dir()
    sig: list[Any] = [str(root), str(drafts_dir()), _LEDGER_WRITES]
    for path in [root / name for name in DATA_FILES] + [ledger_path()]:
        try:
            st = path.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            sig.append(None)
    return tuple(sig)


def _cached_by_data(fn: Callable[[], Any]) -> Callable[[], Any]:
    """CSV 로딩·파싱 결과를 데이터가 바뀔 때까지 재사용한다.

    한 번의 발주 검사에서 같은 파일을 수십 번 다시 읽던 것을 한 번으로 줄인다.
    돌려주는 객체는 여러 곳이 함께 쓰므로 호출하는 쪽에서 고치지 않는다.
    """
    cache: dict[str, Any] = {}

    @functools.wraps(fn)
    def wrapper() -> Any:
        sig = _data_signature()
        if cache.get("sig") != sig:
            cache["value"] = fn()
            cache["sig"] = sig
        return cache["value"]

    wrapper.cache_clear = cache.clear  # type: ignore[attr-defined]
    return wrapper


def _rows(name: str) -> list[dict[str, str]]:
    path = data_dir() / name
    if not path.exists():
        return []
    # 엑셀 'CSV UTF-8'(BOM) 과, 한국어 윈도우 엑셀 기본 'CSV'(cp949) 둘 다 읽는다
    for encoding in ("utf-8-sig", "cp949"):
        try:
            with path.open(encoding=encoding, newline="") as fp:
                return list(csv.DictReader(fp))
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{name} 의 글자 인코딩을 읽을 수 없습니다. UTF-8 로 저장해 주세요.")


# 파일 → 읽다가 건너뛴 행 설명. 도구 결과에 data_warnings 로 붙는다.
_LOAD_WARNINGS: dict[str, list[str]] = {}


def _parse_rows(name: str, parse: Callable[[dict[str, str]], Any]) -> list[Any]:
    """행마다 parse 하고, 망가진 행(날짜·숫자 오류, 빈 칸)은 건너뛰며 경고로 남긴다.

    한 행 때문에 도구 전체가 멈추지 않게 한다.
    """
    out, warnings = [], []
    for i, row in enumerate(_rows(name), start=2):  # 1행은 머리글
        try:
            out.append(parse(row))
        except (ValueError, KeyError, TypeError) as e:
            warnings.append(f"{name} {i}행 건너뜀: {e}")
    _LOAD_WARNINGS[name] = warnings
    return out


def data_warnings() -> list[str]:
    return [w for ws in _LOAD_WARNINGS.values() for w in ws]


_LOOSE_DATE = re.compile(
    r"^\s*(?:(\d{4})\s*[년./-]\s*)?(\d{1,2})\s*[월./-]\s*(\d{1,2})\s*일?\s*(?:\(.\))?\s*$"
)


_IN_REFERENCE = False


def _reference_day() -> date:
    """연도 없는 날짜의 기준: 재고 기준일 (데이터 속 '지금'), 없으면 오늘."""
    global _IN_REFERENCE
    if _IN_REFERENCE:  # 재고 파일을 읽다가 다시 들어온 경우
        return date.today()
    _IN_REFERENCE = True
    try:
        return _inventory()[0] or date.today()
    except Exception:  # 데이터가 없거나 깨져도 날짜 읽기는 계속한다
        return date.today()
    finally:
        _IN_REFERENCE = False


def _d(value: Any) -> date:
    text = str(value).strip()[:10].replace("/", "-").replace(".", "-")
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    # 사람이 적은 날짜: '12월 18일', '12/18', '2026년 12월 18일', '12/18(금)'
    m = _LOOSE_DATE.match(str(value))
    if m:
        month, day = int(m.group(2)), int(m.group(3))
        ref = _reference_day()
        years = [int(m.group(1))] if m.group(1) else [ref.year - 1, ref.year, ref.year + 1]
        found = []
        for y in years:
            try:
                found.append(date(y, month, day))
            except ValueError:
                continue
        if found:
            return min(found, key=lambda d: abs((d - ref).days))  # 연도가 없으면 오늘과 가까운 해
    raise ValueError(
        f"날짜 '{value}'를 읽을 수 없습니다. 2026-12-18 이나 12월 18일처럼 적어 주세요."
    ) from None


def _unit_key(unit: Any) -> tuple[str, ...]:
    """'4kg 박스(8통)' 와 '4kg·8통 박스', '1개' 와 '개' 를 같은 단위로 본다."""
    tokens = re.split(r"[\s()·,/]+", str(unit or "").lower())
    return tuple(sorted(re.sub(r"^1(?=\D)", "", t) for t in tokens if t))


def same_unit(a: Any, b: Any) -> bool:
    return _unit_key(a) == _unit_key(b)


def _num(value: Any) -> float:
    if isinstance(value, bool):  # True == 1 이라 그냥 두면 수량 1 로 읽힌다
        raise ValueError(f"'{value}' 은(는) 수량이 아닙니다.")
    if value in (None, ""):
        return 0.0
    if isinstance(value, str):
        value = value.strip().replace(",", "").rstrip("%").strip()
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{value}' 은(는) 숫자가 아닙니다.") from None
    if not math.isfinite(out):
        raise ValueError(f"'{value}' 은(는) 쓸 수 없는 숫자입니다.")
    return out


def _try_num(value: Any) -> float | None:
    """사람이 입력한 수량용: 숫자로 못 읽으면 None."""
    try:
        return _num(value)
    except (TypeError, ValueError):
        return None


def _clean(x: float) -> float | int:
    """표시용: 정수면 int, 아니면 소수 둘째 자리."""
    r = round(x, 2)
    return int(r) if r == int(r) else r


@dataclass(frozen=True)
class ItemInfo:
    item: str
    unit: str
    supplier: str
    unit_price: float
    shelf_life_days: int
    order_cycle_days: int
    pack_size: float
    delivery_days: frozenset[int] = frozenset()
    """거래처가 배송하는 요일(월=0). 비어 있으면 order_cycle_days 를 쓴다."""
    daily_loss: float = 0.0
    """영업일마다 매출과 별개로 사라지는 양 (폐기, 실사 재고가 장부보다 적은 만큼)."""

    def cover_days(self, delivery: date) -> int:
        """이번 납품분으로 버텨야 하는 일수 = 다음 배송일 전날까지.

        예: 수·토 배송 품목을 토요일에 받으면 토~화 4일을 버텨야 한다.
        """
        if not self.delivery_days:
            return self.order_cycle_days
        for k in range(1, 15):
            if (delivery + timedelta(days=k)).weekday() in self.delivery_days:
                return k
        return self.order_cycle_days


def _weekdays(text: str | None) -> frozenset[int]:
    return frozenset(WEEKDAYS.index(c) for c in (text or "") if c in WEEKDAYS)


@_cached_by_data
def _items() -> dict[str, ItemInfo]:
    def parse(r: dict[str, str]) -> ItemInfo:
        if not (r.get("item") or "").strip():
            raise ValueError("품목명이 비어 있습니다")
        loss = _try_num(r.get("daily_loss"))  # 선택 열: 못 읽으면 0
        return ItemInfo(
            item=r["item"].strip(),
            unit=r["unit"],
            supplier=r["supplier"],
            unit_price=max(0.0, _num(r["unit_price"])),
            shelf_life_days=max(0, int(_num(r["shelf_life_days"]))),
            order_cycle_days=max(1, int(_num(r["order_cycle_days"]))),
            pack_size=max(0.0, _num(r["pack_size"])) or 1.0,
            delivery_days=_weekdays(r.get("delivery_days")),
            daily_loss=max(0.0, loss or 0.0),
        )

    return {i.item: i for i in _parse_rows("items.csv", parse)}


@_cached_by_data
def _suppliers() -> dict[str, dict[str, float]]:
    """거래처 → {min_order, delivery_fee}. 파일이 없으면 빈 dict (제약 없음)."""

    def parse(r: dict[str, str]) -> tuple[str, dict[str, Any]]:
        lead = (r.get("lead_days") or "").strip()
        cutoff = (r.get("order_cutoff") or "").strip()
        if cutoff in ("24:00", "24:00:00"):  # 자정 마감
            cutoff = "23:59"
        if cutoff:
            cutoff = datetime.strptime(cutoff, "%H:%M").strftime("%H:%M")  # 틀리면 이 행만 건너뜀
        return r["supplier"], {
            "min_order": _num(r.get("min_order")),
            "delivery_fee": _num(r.get("delivery_fee")),
            "lead_days": int(_num(lead)) if lead else None,
            "order_cutoff": cutoff or None,
        }

    return dict(_parse_rows("suppliers.csv", parse))


def order_deadline(supplier: str, delivery: date) -> datetime | None:
    """그 납품일을 받으려면 언제까지 주문해야 하는지. 리드타임을 모르면 None."""
    terms = _suppliers().get(supplier)
    if not terms or terms.get("lead_days") is None:
        return None
    day = delivery - timedelta(days=terms["lead_days"])
    hh, mm = (terms.get("order_cutoff") or "23:59").split(":")
    return datetime(day.year, day.month, day.day, int(hh), int(mm))


@_cached_by_data
def _lost_sales() -> list[dict[str, Any]]:
    return _parse_rows(
        "lost_sales.csv",
        lambda r: {"date": _d(r["date"]), "menu": r["menu"], "qty": _num(r["qty"])},
    )


@_cached_by_data
def _sales() -> list[dict[str, Any]]:
    return _parse_rows(
        "sales.csv",
        lambda r: {
            "date": _d(r["date"]),
            "menu": r["menu"],
            "qty": _num(r["qty"]),
            "amount": _num(r["amount"]),
        },
    )


@_cached_by_data
def _inventory() -> tuple[date | None, dict[str, float]]:
    rows = _parse_rows(
        "inventory.csv", lambda r: (_d(r["as_of"]), r["item"], max(0.0, _num(r["on_hand"])))
    )
    if not rows:
        return None, {}
    as_of = max(d for d, _, _ in rows)
    return as_of, {item: q for d, item, q in rows if d == as_of}


def _md(d: date) -> str:
    """사람이 읽는 날짜: 12/22(화)."""
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


_KST = ZoneInfo("Asia/Seoul")


def _dt(value: str) -> datetime:
    """ISO 시각 → 시간대 없는 현지 시각 (데이터의 날짜·마감 시각과 비교용)."""
    try:
        out = datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"시각 '{value}' 을(를) 읽을 수 없습니다 (ISO 형식).") from None
    # 시간대가 붙은 시각(…Z, +00:00)은 한국 시각으로 바꾼 뒤 시간대를 뗀다 (그냥 떼면 9시간 어긋남)
    return out.astimezone(_KST).replace(tzinfo=None) if out.tzinfo else out
