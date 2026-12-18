"""기능 1 수요 예측: 매출 × 레시피 → 품목별 하루 사용량, 요일별 예측."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from restaurant_agent.features.sales_ordering import policy as P
from restaurant_agent.features.sales_ordering.data import (
    MAX_HISTORY_DAYS,
    WEEKDAYS,
    _cached_by_data,
    _d,
    _items,
    _lost_sales,
    _num,
    _parse_rows,
    _sales,
)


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
    return _usage_from(
        list(_sales()) + [{**r, "qty": r["qty"] * P.LOST_DEMAND_SHARE} for r in lost]
    )


def _daily_usage() -> dict[date, dict[str, float]]:
    """사용량 예측의 기본 입력. 품절로 못 판 수요를 넣을지는 LOST_DEMAND_IN_FORECAST."""
    return _demand_usage() if P.LOST_DEMAND_IN_FORECAST else _sales_usage()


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
            if P.TREND_UP_FORECAST and len(same_days) >= 2 and recent > value:
                # 최근 2주가 중앙값보다 높으면(수요가 느는 중) 그쪽: 중앙값은 늦게 따라와 품절이 난다
                value = value + (recent - value) * P.TREND_UP_SHARE
                basis += " (최근 2주 증가 반영)"
            out[item] = {"qty": value, "basis": basis, "cv": cv, "low": low}
        table.append(out)

    if len(_FORECAST_MEMO) > 8:
        _FORECAST_MEMO.clear()
    _FORECAST_MEMO[key] = (usage, table)
    return table


def _day_need(item: str, day: date, usage: dict[date, dict[str, float]]) -> dict[str, Any]:
    """그날 예상 소진 = 매출 기반 사용량 + (영업일이면) 장부 외 손실."""
    fc = forecast_usage(day, usage).get(item, {"qty": 0.0, "basis": "-"})
    info = _items().get(item)
    if info is not None and info.daily_loss and fc["qty"] > 0:
        return {**fc, "qty": fc["qty"] + info.daily_loss, "loss": info.daily_loss}
    return fc


def _daily_forecasts(
    item: str, start: date, days: int, usage: dict[date, dict[str, float]]
) -> list[dict[str, Any]]:
    return [_day_need(item, start + timedelta(days=k), usage) for k in range(days)]
