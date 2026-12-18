"""사장님이 읽는 일정 설명: "무슨 일정 → 얼마나 달라지나"만 짧은 말로.

CalendarEvent.reasons·prep_notes 는 에이전트끼리 주고받고 저장하는 계산 근거라 화면·알림에 그대로 내보내지 않는다.
화면(web/api.py), 알림(tools.py)이 모두 이 문장을 쓴다.
"""

from __future__ import annotations

from restaurant_agent.core.calendar import CalendarEvent
from restaurant_agent.features.event_scout.sales_link import WEEKDAYS, SalesHistory


def _people(e: CalendarEvent) -> str:
    """'매장 손님은 13% 늘고 배달은 7% 줄 것 같아요.'"""
    hall, delivery = round(e.dine_in_impact_pct), round(e.delivery_impact_pct)
    if not hall and not delivery:
        return "손님은 평소와 비슷할 것 같아요."
    if hall and delivery:
        if (hall > 0) == (delivery > 0):
            way = "늘" if hall > 0 else "줄"
            return f"매장 손님은 {abs(hall)}%, 배달은 {abs(delivery)}% {way} 것 같아요."
        first = "늘고" if hall > 0 else "줄고"
        last = "늘" if delivery > 0 else "줄"
        return f"매장 손님은 {abs(hall)}% {first} 배달은 {abs(delivery)}% {last} 것 같아요."
    who, n = ("매장 손님이", hall) if hall else ("배달이", delivery)
    return f"{who} {abs(n)}% {'늘' if n > 0 else '줄'} 것 같아요."


def _money(e: CalendarEvent, sales: SalesHistory | None) -> str:
    """'매출은 평소 토요일(134만원)보다 4만원쯤 늘어요.' 매출 기록이 없거나 1만원이 안 되면 빈 글."""
    day = e.start.date()
    base = sales.baseline(day) if sales else None
    if not base or base.total <= 0:
        return ""
    delta = round(base.total * e.demand_impact_pct / 100 / 10_000)
    if not delta:
        return ""
    usual = f"평소 {WEEKDAYS[day.weekday()]}요일" if base.basis == "same_weekday" else "평소 하루"
    way = "많을" if delta > 0 else "적을"
    return f"매출은 {usual}({round(base.total / 10_000):,}만원)보다 {abs(delta):,}만원쯤 {way} 것 같아요."


def outlook(e: CalendarEvent, sales: SalesHistory | None = None) -> str:
    """이 일정으로 무엇이 얼마나 달라질지 한두 문장."""
    if e.status == "cancelled":
        return "취소됐어요. 평소대로 준비하시면 돼요."
    parts = [_people(e), _money(e, sales)]
    if e.status == "tentative":
        parts.append("아직 확정된 일정은 아니에요.")
    return " ".join(p for p in parts if p)
