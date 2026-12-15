"""정기 일정: 사장님이 시키지 않아도 에이전트가 스스로 일을 시작하는 시각.

프로필의 영업시간·정기 휴무로 정한다 (282브런치: 07:40-14:30, 월 휴무).
  - 아침 일정 점검   영업일마다 문 열기 40분 전 → event_scout.daily_scan
  - 마감 정리·발주   영업일마다 문 닫고 10분 뒤  → sales_ordering.daily_sales_closed
  - 다음 주 근무표   매주 목요일 10:00           → shift_scheduler.weekly_schedule_due (다음 월요일 주)

preferences 로 바꿀 수 있다: scan_time "HH:MM", close_offset_min, schedule_day("목"), schedule_time "HH:MM".
같은 날 같은 일은 한 번만 (이벤트 id 가 auto-<종류>-<날짜>).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from restaurant_agent.core.calendar import KST
from restaurant_agent.core.events import Event
from restaurant_agent.core.profile import OwnerProfile

WEEKDAYS_KO = "월화수목금토일"
_HOURS = re.compile(r"(\d{1,2}):(\d{2})\s*[-~–]\s*(\d{1,2}):(\d{2})")


@dataclass(frozen=True)
class Planned:
    """정해진 시각에 들어올 이벤트 1건 (화면에는 title 로 보인다)."""

    at: datetime
    event: Event
    title: str
    source: str = "schedule"


def _hhmm(text: str) -> time:
    h, m = (int(x) for x in text.split(":"))
    return time(min(h, 23), m)


def business_hours(profile: OwnerProfile) -> tuple[time, time]:
    """(여는 시각, 닫는 시각). 선호 business_hours 또는 업종 설명의 '7:40~14:30'. 없으면 11:00-21:00."""
    for text in (str(profile.preferences.get("business_hours") or ""), profile.cuisine):
        m = _HOURS.search(text)
        if m:
            a, b, c, d = (int(x) for x in m.groups())
            return time(min(a, 23), b), time(min(c, 23), d)
    return time(11), time(21)


def closed_days(profile: OwnerProfile) -> set[int]:
    """정기 휴무 요일 (0=월)."""
    return {
        WEEKDAYS_KO.index(str(v).strip()[0])
        for v in profile.preferences.get("closed_days") or []
        if str(v).strip()[:1] in WEEKDAYS_KO
    }


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=KST)


def plan_day(profile: OwnerProfile, day: date) -> list[Planned]:
    """그날 정기적으로 할 일 (시각 순)."""
    prefs = profile.preferences
    opens, closes = business_hours(profile)
    out: list[Planned] = []
    if day.weekday() not in closed_days(profile):
        scan = (
            _hhmm(prefs["scan_time"])
            if prefs.get("scan_time")
            else (_at(day, opens) - timedelta(minutes=40)).time()
        )
        at = _at(day, scan)
        out.append(
            Planned(
                at,
                Event(
                    id=f"auto-scan-{day:%Y%m%d}",
                    type="event_scout.daily_scan",
                    occurred_at=at,
                    payload={"scan_days_ahead": int(prefs.get("scan_days_ahead", 7))},
                    source="schedule",
                ),
                "아침 동네 일정 점검",
            )
        )
        at = _at(day, closes) + timedelta(minutes=int(prefs.get("close_offset_min", 10)))
        out.append(
            Planned(
                at,
                Event(
                    id=f"auto-close-{day:%Y%m%d}",
                    type="sales_ordering.daily_sales_closed",
                    occurred_at=at,
                    payload={"date": day.isoformat()},
                    source="schedule",
                ),
                "영업 마감: 매출 정리와 발주 추천",
            )
        )
    schedule_day = str(prefs.get("schedule_day", "목"))[:1]
    if WEEKDAYS_KO[day.weekday()] == schedule_day:
        at = _at(day, _hhmm(str(prefs.get("schedule_time", "10:00"))))
        week_start = day + timedelta(days=7 - day.weekday())  # 다음 월요일
        out.append(
            Planned(
                at,
                Event(
                    id=f"auto-shift-{week_start:%Y%m%d}",
                    type="shift_scheduler.weekly_schedule_due",
                    occurred_at=at,
                    payload={"week_start": week_start.isoformat()},
                    source="schedule",
                ),
                f"다음 주({week_start.month}/{week_start.day}~) 근무표 작성",
            )
        )
    return sorted(out, key=lambda p: p.at)


def plan(profile: OwnerProfile, start: datetime, end: datetime) -> list[Planned]:
    """start 초과 ~ end 이하에 할 정기 일 (시각 순)."""
    out: list[Planned] = []
    day = start.date()
    while day <= end.date():
        out += [p for p in plan_day(profile, day) if start < p.at <= end]
        day += timedelta(days=1)
    return out
