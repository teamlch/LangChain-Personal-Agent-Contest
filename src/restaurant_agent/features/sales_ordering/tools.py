"""기능 1 도구: 매출·발주 이력 분석 → 발주 추천 → 발주 실수 확인.

계산은 모두 결정적(deterministic)이라 모델 없이 테스트할 수 있다.
LLM 은 도구 결과를 읽고 사장님에게 보여줄 발주표/확인 사항으로 정리하는 역할만 한다.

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
import difflib
import functools
import json
import math
import os
import re
import statistics
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.tools import tool

from restaurant_agent.core.config import PROJECT_ROOT
from restaurant_agent.core.wording import amount as _amt  # 수량+단위 ('160판(30구)')
from restaurant_agent.core.wording import josa as _josa  # 받침에 맞는 조사

WEEKDAYS = "월화수목금토일"
MAX_HISTORY_DAYS = 62

# 판단 기준 (README 에 같은 값으로 설명)
QTY_RATIO_ALERT = 3.0  # 평소 발주량의 3배 이상 / 1/3 이하면 수량 이상
RECOMMEND_GAP_ALERT = 0.5  # 추천치와 50% 이상 차이
PRICE_CHANGE_ALERT = 0.15  # 직전 단가 대비 15% 이상 변동
USUAL_ITEM_RATIO = 0.8  # 같은 거래처 발주의 80% 이상에 들어가던 품목이 빠지면 누락 의심
USUAL_ITEM_RATIO_IF_NEEDED = 0.7  # ...이번 납품분에 추천량이 있으면 70% 이상이어도 누락 의심
# 매출 기반 과소/과다 발주 (납품일 재고 + 발주량 = 공급량을 매출로 예측한 소진량과 비교)
SHORTAGE_HIGH = (
    0.8  # 공급량이 발주 주기 예상 소진량의 80% 미만이면 high (그 이상~100% 미만은 medium)
)
OVERSTOCK_RATIO = 2.0  # 공급량이 발주 주기 예상 소진량의 2배 이상이면 과다
OVERSTOCK_MAX_DAYS = 7  # ...이면서 1주일(또는 유통기한) 안에 다 못 쓸 만큼일 때만 '재고 과다'
DEFAULT_WASTE_ALERT_PCT = 10.0  # max_waste_pct 가 없을 때 쓰는 폐기 예상 경고 기준(%)
MAX_HORIZON_DAYS = 30  # 추천 가능한 납품일: 재고 기준일 + 30일까지
# 품절로 못 판 수요(lost_sales.csv)를 사용량 예측에 더할지, 더한다면 몇 % 를 (0~1)
# (품절 중 같은 손님이 여러 번 시도한 주문·결국 안 살 주문도 섞여 있어 전부 믿으면 과다 발주가 는다)
LOST_DEMAND_IN_FORECAST = True
LOST_DEMAND_SHARE = 0.5
# 폐기 예상 판단에도 더할지. 품절 쪽은 수요를 크게, 폐기 쪽은 실제 판매만큼만 보는 게 각각 안전하다.
WASTE_CHECK_USES_LOST = False
# 폐기 판단에 '낮게 본 예측'(최근 2주 같은 요일 평균이 더 낮으면 그 값)을 쓸지
WASTE_CHECK_LOW = True
# 품절 쪽 대칭: 최근 2주 같은 요일 평균이 중앙값보다 높으면 그 차이의 TREND_UP_SHARE 만큼 올린다
TREND_UP_FORECAST = True
TREND_UP_SHARE = 1.0
WASTE_CHECK_Z = 0.5
# 한 포장을 빼면 모자라지만 폐기도 예상될 때 '참고'로 양쪽 위험을 알릴지
WASTE_TRADEOFF_NOTE = True
# '폐기 예상' 수정 요청은 평소 예측(중앙값)으로도 폐기 한도를 넘을 때만
REQUEST_NEEDS_MEDIAN_WASTE = True
# 수요 변동 여유분: 여유분 = max(프로필 여유분, z × 같은 요일 사용량 변동 계수), 최대 VARIABILITY_CAP_PCT
VARIABILITY_Z = 0.5
VARIABILITY_CAP_PCT = 40.0
VARIABILITY_MAX_SHELF = 10  # 빨리 상하는 품목만 (오래 가는 품목은 다음 입고로 메울 수 있다)
# 오래 가는 품목(유통기한 LONG_SHELF_DAYS 일 이상)은 버릴 위험이 거의 없으니 여유분을 최소 이만큼
LONG_SHELF_DAYS = 30
LONG_SHELF_SAFETY_PCT = 30.0
# 사장님께 수정 요청(승인)을 보내는 경고. 나머지(재고 과다, 추천과 차이, 평소와 다른 수량 등)는
# 참고로만 보고한다. 실제 매장 백테스트에서 '폐기 예상'만 절반 가까이 실제 폐기로 이어졌고,
# 재고 과다·추천과 차이·조금 모자람(medium) 경고는 대부분 문제가 없었다 (README 참고).
REQUEST_KINDS = {"usual_item_missing", "unknown_item", "invalid_qty"}
HIGH_ONLY_REQUEST_KINDS = {"order_too_large", "order_too_small"}
# 폐기 예상이 한 포장도 안 되고 금액도 이보다 작으면 수정 요청(승인) 대신 참고로만
MIN_WASTE_REQUEST_WON = 5000
# 직전 단가의 이 배수 이상·이하면 자릿수 오타로 보고 '확인 필요'
PRICE_TYPO_RATIO = 3.0
# 포장 단위로 올린 몫이 폐기 한도를 넘기면 여유분을 빼고 낮춘다 (백테스트 비교용 스위치)
PACK_WASTE_GUARD = True
# 납품일 재고에서 그 전에 상하는 기존 재고를 뺀다 (유통기한 LONG_SHELF_DAYS 일 미만 품목)
EXPIRY_AWARE_STOCK = True
# 폐기 균형: 여유분이 이 값 이하인(보수적, '조금 모자라도 됨') 사장님은 상할 재고 때문에만 새로 사는 포장이
# EXPIRY_SKIP_WASTE_SHARE 넘게 버려질 것 같으면 사지 않는다. 품절 회피 사장님은 그래도 산다.
# (282 시뮬레이션: 보수적 프로필은 이 규칙으로 지금보다 품절·폐기 둘 다 적고, 품절 회피 프로필은 사는 쪽이
#  못 판 이익이 훨씬 적다 — README)
CONSERVATIVE_SAFETY_PCT = 5.0
EXPIRY_SKIP_WASTE_SHARE = 0.3


# 평소의 이 배수 이상(또는 그 역수 이하)이면 0 하나 더/덜 넣은 입력 실수로 본다 (안내 문구와 같은 기준)
TYPO_RATIO = 8


def _extreme(ratio: Any) -> bool:
    """평소의 8배 이상이나 1/8 이하: 거의 입력 실수 (0 하나 더/덜)."""
    return isinstance(ratio, (int, float)) and (ratio >= TYPO_RATIO or 0 < ratio <= 1 / TYPO_RATIO)


def _is_request(kind: str, severity: str) -> bool:
    return kind in REQUEST_KINDS or (kind in HIGH_ONLY_REQUEST_KINDS and severity == "high")


# 수정안은 없지만 사장님이 꼭 봐야 하는 경고
CONFIRM_KINDS = {
    "duplicate_order_id",
    "duplicate_delivery",
    "duplicate_line",
    "unit_mismatch",
    "missing_item_name",
    "past_delivery",
    "past_cutoff",
    "price_typo",
    "supplier_mismatch",
    "draft_item_missing",
    "empty_order",
    "missing_supplier",
    "missing_order_id",
    "correction_target_missing",
    "far_delivery",
}
# 발주일보다 이만큼 넘게 뒤의 납품일은 날짜를 잘못 적었을 수 있다
FAR_DELIVERY_DAYS = 14
# 납품일 문제 (받을 수 있는 날이 있으면 수정 요청으로 납품일을 바꾼다)
DATE_KINDS = {"not_delivery_day", "store_closed"}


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


# 발주로 못 줄여 남을 재료 중 이 금액 이상이고 한 포장의 10% 이상만 알린다 (자잘한 것 제외)
CANNOT_CUT_ALERT_KRW = 1000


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
            if x["value_krw"] >= CANNOT_CUT_ALERT_KRW
            and x["less_usage"] >= 0.1 * items[x["item"]].pack_size
        ],
        "by_supplier": sorted(
            by_supplier.values(), key=lambda g: (g["delivery_date"], g["supplier"])
        ),
        "saved_krw": sum(x["saved_krw"] for x in changed),
        "less_usage": {k: round(v, 3) for k, v in less.items()},
    }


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
    global _LEDGER_WRITES
    with _LEDGER_LOCK, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _LEDGER_WRITES += 1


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
        if not lines or lines[0].get("source") != "draft" or oid == by_order_id:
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
    global _LEDGER_WRITES
    path = ledger_path()
    with _LEDGER_LOCK:
        if not path.exists() or path.stat().st_size <= size:
            return
        with path.open("r+b") as f:
            f.truncate(size)
        _LEDGER_WRITES += 1


def reset_order_ledger() -> None:
    """장부와 소진 보정을 비운다 (이벤트 재생을 처음부터 다시 할 때)."""
    global _LEDGER_WRITES
    with _LEDGER_LOCK:
        ledger_path().unlink(missing_ok=True)
        _LEDGER_WRITES += 1
    usage_adjustments_path().unlink(missing_ok=True)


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


# 늦은 주문을 이만큼 받아준 거래처는 마감이 지나도 '확인 필요' 대신 '참고'
LATE_ACCEPTED_MIN = 3


@_cached_by_data
def _orders_by_item() -> dict[str, list[dict[str, Any]]]:
    """품목 → 발주 이력 (날짜순). 품목마다 전체 이력을 훑지 않도록."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in _orders():
        out[o["item"]].append(o)
    return dict(out)


@_cached_by_data
def _inventory() -> tuple[date | None, dict[str, float]]:
    rows = _parse_rows(
        "inventory.csv", lambda r: (_d(r["as_of"]), r["item"], max(0.0, _num(r["on_hand"])))
    )
    if not rows:
        return None, {}
    as_of = max(d for d, _, _ in rows)
    return as_of, {item: q for d, item, q in rows if d == as_of}


def _usage_from(demand: list[dict[str, Any]]) -> dict[date, dict[str, float]]:
    recipe: dict[str, list[tuple[str, float]]] = defaultdict(list)
    # 망가진 행은 건너뛰고 경고로 남긴다 (한 행 때문에 추천·검사 전체가 멈추지 않게)
    for menu, item, per in _parse_rows(
        "recipes.csv", lambda r: (r["menu"], r["item"], _num(r["qty_per_menu"]))
    ):
        recipe[menu].append((item, per))
    usage: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for s in demand:
        for item, per in recipe.get(s["menu"], []):
            usage[s["date"]][item] += s["qty"] * per
    return {d: dict(v) for d, v in sorted(usage.items())}


@_cached_by_data
def _sales_usage() -> dict[date, dict[str, float]]:
    """실제 판매량 × 레시피 → 일별 식자재 소진량."""
    return _usage_from(list(_sales()))


@_cached_by_data
def _demand_usage() -> dict[date, dict[str, float]]:
    """(판매량 + 품절로 못 판 수량) × 레시피 → 일별 식자재 수요."""
    lost = _lost_sales()
    if not lost:
        return _sales_usage()
    return _usage_from(list(_sales()) + [{**r, "qty": r["qty"] * LOST_DEMAND_SHARE} for r in lost])


def _daily_usage() -> dict[date, dict[str, float]]:
    """사용량 예측의 기본 입력. 품절로 못 판 수요를 넣을지는 LOST_DEMAND_IN_FORECAST."""
    return _demand_usage() if LOST_DEMAND_IN_FORECAST else _sales_usage()


def _check_range(start_date: str, end_date: str) -> tuple[date, date]:
    start, end = _d(start_date), _d(end_date)
    if end < start:
        raise ValueError(f"end_date({end}) 가 start_date({start}) 보다 앞섭니다.")
    if (end - start).days + 1 > MAX_HISTORY_DAYS:
        raise ValueError(f"한 번에 {MAX_HISTORY_DAYS}일까지만 조회합니다.")
    return start, end


# ---- 계산 (도구와 테스트가 함께 쓰는 순수 함수) ------------------------------------------


def forecast_usage(
    target: date, usage: dict[date, dict[str, float]], lookback_days: int = 28
) -> dict[str, dict[str, Any]]:
    """target 날짜의 품목별 예상 소진량.

    최근 lookback_days 일 중 같은 요일의 중앙값을 쓴다 (경기 같은 이례적인 날에 덜 흔들림).
    같은 요일 표본이 2개 미만이면 전체 중앙값으로 대신한다.
    """
    if not usage:
        return {}
    return _weekday_forecast_table(usage, lookback_days)[target.weekday()]


# 예측은 target 의 요일에만 좌우되므로 요일 7개 × 품목을 한 번만 계산해 둔다.
# (예전에는 날짜마다·품목마다 창 전체를 다시 훑어 품목 수² × 일수 만큼 계산했다)
_FORECAST_MEMO: dict[tuple[int, int], tuple[Any, list[dict[str, dict[str, Any]]]]] = {}


def _weekday_forecast_table(
    usage: dict[date, dict[str, float]], lookback_days: int
) -> list[dict[str, dict[str, Any]]]:
    key = (id(usage), lookback_days)
    hit = _FORECAST_MEMO.get(key)
    if hit is not None and hit[0] is usage:  # id 재사용 방지: 같은 객체일 때만
        return hit[1]

    last = max(usage)
    window = [d for d in usage if last - timedelta(days=lookback_days - 1) <= d <= last]
    items = sorted({i for d in window for i in usage[d]})
    table: list[dict[str, dict[str, Any]]] = []
    for wd in range(7):
        same_days = [d for d in window if d.weekday() == wd]
        out = {}
        span = (last - min(window)).days + 1 if window else 0
        for item in items:
            if not same_days and span >= 14:
                # 최근 2주 넘게 이 요일 매출이 한 번도 없으면 정기 휴무로 본다
                out[item] = {
                    "qty": 0.0,
                    "basis": f"최근 {span}일 동안 {WEEKDAYS[wd]}요일 영업 기록 없음(휴무)",
                }
                continue
            if len(same_days) >= 2:
                sample = [usage[d].get(item, 0.0) for d in same_days]
                value = statistics.median(sample)
                basis = f"최근 {len(sample)}주 {WEEKDAYS[wd]}요일 중앙값"
            else:
                sample = [usage[d].get(item, 0.0) for d in window]
                value, basis = statistics.median(sample), f"최근 {len(sample)}일 중앙값"
            # 변동 계수: 같은 요일 사용량이 중앙값에서 얼마나 흔들리는지 (여유분 계산용)
            cv = statistics.pstdev(sample) / value if value > 0 and len(sample) >= 2 else 0.0
            # 낮게 본 예측: 최근 2번(같은 요일)의 평균이 중앙값보다 낮으면 그쪽. 수요가 줄고 있을 때
            # 중앙값은 늦게 따라와서, 폐기 판단에 쓰면 '다 쓸 것'으로 잘못 본다.
            recent = statistics.fmean(sample[-2:]) if len(sample) >= 2 else value
            low = min(value, recent)
            if TREND_UP_FORECAST and len(same_days) >= 2 and recent > value:
                # 최근 2주가 중앙값보다 높으면(수요가 느는 중) 그쪽: 중앙값은 늦게 따라와 품절이 난다
                value = value + (recent - value) * TREND_UP_SHARE
                basis += " (최근 2주 증가 반영)"
            out[item] = {"qty": value, "basis": basis, "cv": cv, "low": low}
        table.append(out)

    if len(_FORECAST_MEMO) > 8:
        _FORECAST_MEMO.clear()
    _FORECAST_MEMO[key] = (usage, table)
    return table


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
        and EXPIRY_AWARE_STOCK
        and info is not None
        and 0 < info.shelf_life_days < LONG_SHELF_DAYS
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


def _day_need(item: str, day: date, usage: dict[date, dict[str, float]]) -> dict[str, Any]:
    """그날 예상 소진 = 매출 기반 사용량 + (영업일이면) 장부 외 손실."""
    fc = forecast_usage(day, usage).get(item, {"qty": 0.0, "basis": "-"})
    info = _items().get(item)
    if info is not None and info.daily_loss and fc["qty"] > 0:
        return {**fc, "qty": fc["qty"] + info.daily_loss, "loss": info.daily_loss}
    return fc


def _usable_within_shelf(
    info: ItemInfo, start: date, usage: dict[date, dict[str, float]], low: bool | None = None
) -> float:
    """유통기한 안에 쓸 수 있는 양 (폐기 예상 판단용).

    폐기 쪽은 보수적으로(적게 쓴다고) 본다: 품절로 못 판 수요는 빼고 (WASTE_CHECK_USES_LOST),
    최근 수요가 줄었거나 변동이 큰 품목은 낮은 예측을 쓴다 (WASTE_CHECK_LOW, WASTE_CHECK_Z).
    """
    if not WASTE_CHECK_USES_LOST:
        usage = _sales_usage()
    total = 0.0
    for f in _daily_forecasts(info.item, start, info.shelf_life_days, usage):
        loss = f.get("loss", 0.0)
        sales = f["qty"] - loss
        if WASTE_CHECK_LOW if low is None else low:
            # 변동이 큰 품목은 평소보다 덜 팔리는 날도 있다 (품절 쪽 여유분과 같은 z 를 반대로)
            cut = min(WASTE_CHECK_Z * f.get("cv", 0.0), VARIABILITY_CAP_PCT / 100)
            sales = min(sales * (1 - cut), f.get("low", sales))
        total += sales + loss
    return total


def _daily_forecasts(
    item: str, start: date, days: int, usage: dict[date, dict[str, float]]
) -> list[dict[str, Any]]:
    return [_day_need(item, start + timedelta(days=k), usage) for k in range(days)]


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
        variability_z = VARIABILITY_Z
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
    if (target - as_of).days > MAX_HORIZON_DAYS:
        return {
            "status": "error",
            "message": f"재고 기준일({as_of})부터 {MAX_HORIZON_DAYS}일 안의 날짜만 추천할 수 있습니다 "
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

        if info.shelf_life_days >= LONG_SHELF_DAYS and LONG_SHELF_SAFETY_PCT > buffer_pct:
            buffer_pct = LONG_SHELF_SAFETY_PCT
            notes.append(
                f"유통기한 {info.shelf_life_days}일로 오래 가는 품목이라 여유분 {LONG_SHELF_SAFETY_PCT:g}%"
            )
        if variability_z > 0 and info.shelf_life_days <= VARIABILITY_MAX_SHELF:
            cv = max((f.get("cv", 0.0) for f in fc), default=0.0)
            var_pct = min(VARIABILITY_CAP_PCT, variability_z * cv * 100)
            if var_pct > buffer_pct:
                buffer_pct = var_pct
                notes.append(f"수요가 들쭉날쭉한 품목이라 여유분 {var_pct:.0f}% (요일별 변동 기준)")
        shortfall = need * (1 + buffer_pct / 100) - at_delivery
        qty = math.ceil(shortfall / info.pack_size - 1e-9) * info.pack_size if shortfall > 0 else 0
        # 포장 단위로 올린 몫이 폐기 한도를 넘기면, 여유분 없이도 버틸 수 있는 만큼만 시킨다.
        # (여유분 때문에 큰 포장을 하나 더 사서 버리는 일을 막는다. 예상 소진 자체는 항상 채운다.)
        if PACK_WASTE_GUARD and qty and info.shelf_life_days < 999:
            bare = need - at_delivery
            q_min = math.ceil(bare / info.pack_size - 1e-9) * info.pack_size if bare > 0 else 0
            if q_min < qty:
                supply = at_delivery + qty
                usable = _usable_within_shelf(info, target, usage, low=True) * factor
                waste = max(0.0, min(supply - usable, qty))
                limit = max_waste_pct if max_waste_pct is not None else DEFAULT_WASTE_ALERT_PCT
                if waste > 0 and waste / supply * 100 > limit:
                    notes.append(
                        f"포장 단위로 올리면 유통기한 안에 약 {_amt(waste, info.unit)} 폐기 예상이라 "
                        f"여유분을 빼고 {_josa(_amt(q_min, info.unit), '로')} 낮춤"
                    )
                    qty = q_min
        if (
            EXPIRY_SKIP_WASTE_SHARE
            and qty
            and EXPIRY_AWARE_STOCK
            and safety_stock_pct <= CONSERVATIVE_SAFETY_PCT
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
                if waste / qty > EXPIRY_SKIP_WASTE_SHARE:
                    notes.append(
                        f"남은 재고가 납품 전후로 상하지만, 새로 사도 유통기한 안에 약 "
                        f"{_josa(_amt(waste, info.unit), '을')} 버리게 되어 사지 않음 (품절될 수 있음)"
                    )
                    qty = 0
        if qty and info.shelf_life_days < LONG_SHELF_DAYS:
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
                        if accepted >= LATE_ACCEPTED_MIN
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

    return {
        "status": "ok",
        "target_date": target.isoformat(),
        "stock_as_of": as_of.isoformat(),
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


MIN_ORDER_FILL_SHELF = 7  # 최소 주문액을 채우려고 미리 살 수 있는 품목: 유통기한 이 일수 이상
MIN_ORDER_FILL_DAYS = 7  # 다음 배송분 이후 이 일수 안에 쓸 만큼만 미리 산다


def _min_order_fill(
    supplier: str, target: date, short_by: float, usage: dict[date, dict[str, float]]
) -> list[dict[str, Any]]:
    """최소 주문액 미달분을 채울 후보: 같은 거래처의 오래 가는 품목 중 곧 쓸 것 (오래 가는 것부터)."""
    picks: list[dict[str, Any]] = []
    total = 0.0
    items = [
        i
        for i in _items().values()
        if i.supplier == supplier and i.shelf_life_days >= MIN_ORDER_FILL_SHELF and i.unit_price > 0
    ]
    for info in sorted(items, key=lambda i: (-i.shelf_life_days, i.item)):
        if total >= short_by:
            break
        start = target + timedelta(days=info.cover_days(target))
        days = min(MIN_ORDER_FILL_DAYS, info.shelf_life_days - info.cover_days(target))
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


def _md(d: date) -> str:
    """사람이 읽는 날짜: 12/22(화)."""
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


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
            "severity": "high" if supply < need * SHORTAGE_HIGH else "medium",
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
    limit = max_waste_pct if max_waste_pct is not None else DEFAULT_WASTE_ALERT_PCT
    # 수정 요청(high)은 평소 예측으로도 폐기가 날 때만. 수요가 줄 때만 폐기라면 '참고'.
    usable_mid = _usable_within_shelf(info, delivery_date, usage, low=False)
    waste_mid = max(0.0, min(supply - usable_mid, qty))
    sure = REQUEST_NEEDS_MEDIAN_WASTE is False or waste_mid / supply * 100 > limit
    if pack_bound:
        if WASTE_TRADEOFF_NOTE and waste > 0 and waste_pct > limit:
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
        item, delivery_date, min(info.shelf_life_days, OVERSTOCK_MAX_DAYS), usage
    )
    if supply >= need * OVERSTOCK_RATIO and supply > sum(f["qty"] for f in week):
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
        and (delivery_date - ordered_at.date()).days > FAR_DELIVERY_DAYS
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
        if accepted >= LATE_ACCEPTED_MIN:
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
            if ratio >= QTY_RATIO_ALERT or ratio <= 1 / QTY_RATIO_ALERT:
                hint = ""
                typo_qty = None
                if TYPO_RATIO <= ratio <= 12:
                    typo_qty = qty / 10
                    meant = _josa(_amt(qty / 10, info.unit), "을")
                    hint = f" {meant} 넣으려다 0을 하나 더 입력했을 수 있습니다."
                elif 0.08 <= ratio <= 1 / TYPO_RATIO:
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
            and 0 < (sales_issue.get("expected_waste_cost") or 0) < MIN_WASTE_REQUEST_WON
            and (sales_issue.get("expected_waste") or 0) < info.pack_size
        ):
            sales_issue["severity"] = "medium"  # 한 포장도 안 되는 몇천 원어치 폐기: 알려만 둔다
        if sales_issue:
            msg = sales_issue.pop("message")
            sev = sales_issue.pop("severity")
            kind = sales_issue.pop("kind")
            sales_issue.pop("item")
            suggested = rec_line["recommended_qty"] if rec_line else None
            request = _is_request(kind, sev)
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
            if rq and abs(qty - rq) / rq >= RECOMMEND_GAP_ALERT:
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
                new_price >= last_price * PRICE_TYPO_RATIO
                or new_price <= last_price / PRICE_TYPO_RATIO
            )
            if typo:
                add(
                    "high",
                    "price_typo",
                    name,
                    f"{name} 단가 {new_price:,.0f}원: 직전 {last_price:,.0f}원의 "
                    f"{new_price / last_price:,.1f}배입니다. 자릿수를 잘못 입력했을 수 있습니다.",
                )
            elif last_price and abs(new_price - last_price) / last_price >= PRICE_CHANGE_ALERT:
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
                    "승인한 발주서" if o.get("source") == "draft" else o["order_id"]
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
            if name in seen_items or share < USUAL_ITEM_RATIO_IF_NEEDED:
                continue
            rec_line = recommendation.get(name) if recommendation else None
            suggested = rec_line["recommended_qty"] if rec_line else None
            if suggested == 0:
                continue  # 재고로 충분해서 이번엔 안 시켜도 되는 품목
            if share < USUAL_ITEM_RATIO and not suggested:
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
        if i["type"] in DATE_KINDS and proposed_delivery:
            i["action"] = "수정 요청"
        elif requested and _is_request(i["type"], i["severity"]):
            i["action"] = "수정 요청"
        elif (
            i["type"] in CONFIRM_KINDS
            or i["type"] in REQUEST_KINDS
            or i["type"] in DATE_KINDS
            or (i["type"] == "qty_outlier" and _extreme(i.get("ratio")))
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


_KST = ZoneInfo("Asia/Seoul")


def _dt(value: str) -> datetime:
    """ISO 시각 → 시간대 없는 현지 시각 (데이터의 날짜·마감 시각과 비교용)."""
    try:
        out = datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"시각 '{value}' 을(를) 읽을 수 없습니다 (ISO 형식).") from None
    # 시간대가 붙은 시각(…Z, +00:00)은 한국 시각으로 바꾼 뒤 시간대를 뗀다 (그냥 떼면 9시간 어긋남)
    return out.astimezone(_KST).replace(tzinfo=None) if out.tzinfo else out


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
    if given and given > 0 and (not base or abs(given - base) / base < PRICE_CHANGE_ALERT):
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
