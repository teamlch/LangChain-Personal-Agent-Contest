"""모든 기능이 쓸 수 있는 캘린더 읽기 도구.

사용법 (각 기능의 tools.py):

    from restaurant_agent.core.calendar_tools import CALENDAR_READ_TOOLS
    TOOLS = [..., *CALENDAR_READ_TOOLS]

코드에서 직접 쓸 때:

    from restaurant_agent.core.calendar_tools import get_store
    pct = get_store().daily_demand_adjustment(date(2026, 12, 20))
"""

from __future__ import annotations

from datetime import date
from typing import Any

from langchain_core.tools import tool

from restaurant_agent.core.calendar import CalendarStore
from restaurant_agent.core.config import Settings


def get_store() -> CalendarStore:
    return CalendarStore(Settings.load().calendar_path)


@tool
def get_calendar_events(
    start_date: str,
    end_date: str,
    min_impact_pct: float = 0.0,
    categories: list[str] | None = None,
) -> dict[str, Any]:
    """공용 캘린더에서 기간(YYYY-MM-DD) 안의 매출 영향 일정을 조회한다.

    각 일정: 제목, 카테고리(sports/concert/game/performance/festival/holiday/weather/hype/local_change),
    세부 종류 kind, 시작·종료, 예상 증감(%) — demand_impact_pct(합계), delivery_impact_pct(배달),
    dine_in_impact_pct(내방), 피크 시간, 준비 사항, 근거 URL, 상태(scheduled/tentative/changed/cancelled).
    캘린더에 없는 날은 평시와 같다고 보면 된다 (영향이 작은 행사는 기록하지 않음).
    min_impact_pct: 이 값(절댓값) 이상 영향이 있는 일정만.
    """
    events = get_store().query(
        date.fromisoformat(start_date),
        date.fromisoformat(end_date),
        categories=categories,
        min_impact_pct=min_impact_pct or None,
    )
    return {"count": len(events), "events": [e.summary() for e in events]}


@tool
def get_daily_demand_adjustment(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD) 의 날짜별 예상 증감(%). 0 이면 평시와 같다.

    각 날짜: total(매출 합계, 발주량 보정), delivery(배달 주문 → 주방·배달 인력),
    dine_in(내방 손님 → 홀 인력·좌석).
    """
    store = get_store()
    d, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    out = {}
    while d <= end:
        out[d.isoformat()] = store.daily_channel_adjustment(d)
        d = date.fromordinal(d.toordinal() + 1)
    return {"adjustment_pct_by_date": out}


CALENDAR_READ_TOOLS = [get_calendar_events, get_daily_demand_adjustment]
