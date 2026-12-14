"""지난 이벤트의 '예측 vs 실제 매출'을 비교해 다음 예측을 보정한다.

캘린더(예측)와 가상 매출 데이터(실제)를 맞대어
  - 이벤트 날 실제 매출이 평소(같은 요일, 이벤트 날 제외)보다 몇 % 달랐는지
  - 예측이 얼마나 맞았는지 (실제/예측 비율)
를 구하고, 같은 종류 이벤트가 2번 이상 쌓이면 그 비율(중앙값, 0.5~1.5배)로 다음 예측을 조정한다.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date

from restaurant_agent.core.calendar import CalendarEvent
from restaurant_agent.features.event_scout.sales_link import SalesHistory

MIN_SAMPLES = 2
CLAMP = (0.5, 1.5)


@dataclass
class Outcome:
    event_id: str
    title: str
    kind: str
    day: date
    predicted: dict[str, float]
    actual: dict[str, float | None]
    ratio: float | None  # 실제/예측 (매출 합계 기준). 예측이 0이면 None

    def to_dict(self) -> dict:
        return {
            "date": self.day.isoformat(),
            "title": self.title,
            "kind": self.kind,
            "predicted_pct": self.predicted,
            "actual_pct": self.actual,
            "actual_over_predicted": self.ratio,
        }


def outcomes(history: SalesHistory, events: list[CalendarEvent], today: date) -> list[Outcome]:
    """매출 기록이 있는 지난 이벤트들의 예측·실제 비교."""
    past = [e for e in events if e.status != "cancelled" and e.start.date() < today]
    event_days = {e.start.date() for e in past}
    out = []
    for e in past:
        d = e.start.date()
        actual = history.uplift(d, exclude=event_days)
        if actual is None or actual["total"] is None:
            continue
        predicted = {
            "total": e.demand_impact_pct,
            "delivery": e.delivery_impact_pct,
            "dine_in": e.dine_in_impact_pct,
        }
        ratio = round(actual["total"] / e.demand_impact_pct, 2) if e.demand_impact_pct else None
        out.append(Outcome(e.id, e.title, e.kind or e.category, d, predicted, actual, ratio))
    return out


def factor_for(kind: str, results: list[Outcome]) -> tuple[float, str] | None:
    """같은 종류 이벤트의 실제/예측 비율로 보정 배수. 표본이 부족하면 None."""
    ratios = [o.ratio for o in results if o.kind == kind and o.ratio is not None and o.ratio > 0]
    if len(ratios) < MIN_SAMPLES:
        return None
    f = min(max(statistics.median(ratios), CLAMP[0]), CLAMP[1])
    return round(
        f, 2
    ), f"지난 같은 종류 이벤트 {len(ratios)}건의 실제 매출은 예측의 {f:.2f}배 → 보정"


def accuracy(results: list[Outcome]) -> dict:
    """예측 오차 요약 (매출 합계 기준, %p)."""
    errs = [abs((o.actual["total"] or 0) - o.predicted["total"]) for o in results]
    return {
        "events_compared": len(results),
        "mean_abs_error_pctp": round(statistics.mean(errs), 1) if errs else None,
    }
