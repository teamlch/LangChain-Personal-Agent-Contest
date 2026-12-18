"""사장님이 읽는 일정 설명: 예상만 짧게, 계산 근거는 내보내지 않는다."""

from datetime import date, datetime, timedelta

import pytest

from restaurant_agent.core.calendar import CalendarEvent
from restaurant_agent.features.event_scout.owner_text import outlook
from restaurant_agent.features.event_scout.sales_link import SalesDay, SalesHistory

SAT = date(2026, 12, 19)


def _event(hall=0.0, delivery=0.0, total=0.0, **kw):
    return CalendarEvent(
        title="스케이트장 개장",
        start=datetime(2026, 12, 19, 10),
        dine_in_impact_pct=hall,
        delivery_impact_pct=delivery,
        demand_impact_pct=total,
        reasons=["관객층(locals)과 업종 친화도 0.9"],
        **kw,
    )


@pytest.mark.parametrize(
    ("hall", "delivery", "text"),
    [
        (13, -7, "매장 손님은 13% 늘고 배달은 7% 줄 것 같아요."),
        (-9, -12, "매장 손님은 9%, 배달은 12% 줄 것 같아요."),
        (0, 11, "배달이 11% 늘 것 같아요."),
        (0.3, 0, "손님은 평소와 비슷할 것 같아요."),
    ],
)
def test_outlook_says_who_and_how_much(hall, delivery, text):
    assert outlook(_event(hall, delivery)) == text


def test_outlook_adds_money_from_usual_weekday_sales():
    days = {
        d: SalesDay(d, total=1_340_000, delivery=640_000, dine_in=700_000)
        for d in (SAT - timedelta(weeks=w) for w in range(1, 5))
    }
    text = outlook(_event(13, -7, 3), SalesHistory(days=days, has_channel=True, sources=[]))
    assert text.endswith("매출은 평소 토요일(134만원)보다 4만원쯤 많을 것 같아요.")
    assert "친화도" not in text


def test_outlook_for_cancelled_and_tentative():
    assert outlook(_event(13, status="cancelled")).startswith("취소됐어요")
    assert outlook(_event(13, status="tentative")).endswith("아직 확정된 일정은 아니에요.")
