"""공용 기본 프로필 282브런치(아침·점심 장사, 월요일 휴무, 분당 구미동)로 판단이 치킨집과 달라지는지."""

import csv
from datetime import date, datetime
from pathlib import Path

import pytest

from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.event_scout.relevance import (
    business_hours,
    closed_days,
    cuisine_group,
    risk_multiplier,
    score_event,
)
from restaurant_agent.features.event_scout.sales_link import SalesHistory

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"
TODAY = date(2026, 12, 16)


@pytest.fixture
def brunch():
    return OwnerProfile.load(EXAMPLES / "owner_profile.json")


@pytest.fixture
def chicken():
    return OwnerProfile.load(EXAMPLES / "owner_profile_chicken.json")


def test_profile_basics(brunch):
    assert cuisine_group(brunch.cuisine) == "brunch"
    assert business_hours(brunch) == "07:40-14:30"
    assert closed_days(brunch) == {0}
    assert brunch.location().nearby_venues == ("탄천종합운동장", "성남아트센터")


def test_hours_from_cuisine_text_when_missing(brunch):
    brunch.preferences.pop("business_hours")
    assert business_hours(brunch) == "07:40-14:30"


def test_risk_text():
    assert risk_multiplier("품절 회피 우선") == 1.2
    assert risk_multiplier("폐기 최소화") == 0.8
    assert risk_multiplier("보수적") == 0.8


def test_evening_broadcast_matters_for_chicken_not_brunch(brunch, chicken):
    args = ("국가대표 평가전", "national_team_match", datetime(2026, 12, 19, 20), TODAY)
    assert score_event(brunch, *args).is_normal_day
    assert not score_event(chicken, *args).is_normal_day


def test_lunch_festival_in_neighborhood_matters_for_brunch(brunch, chicken):
    args = ("구미동 크리스마스 마켓", "local_festival", datetime(2026, 12, 19, 11), TODAY)
    r = score_event(brunch, *args, location="성남시 분당구 구미동")
    assert r.dine_in_impact_pct > 10 and r.should_notify
    assert score_event(chicken, *args, location="성남시 분당구 구미동").is_normal_day


def test_closed_day_has_no_impact(brunch):
    monday = datetime(2026, 12, 21, 11)
    r = score_event(brunch, "구미동 크리스마스 마켓", "local_festival", monday, TODAY, "구미동")
    assert r.is_normal_day
    assert any("정기 휴무" in x for x in r.reasons)


def test_reads_order_csv_skipping_cancelled(tmp_path):
    path = tmp_path / "01_sales_orders.csv"
    rows = [
        ("2026-12-15", "홀", "10000", "9000", "완료"),
        ("2026-12-15", "배민", "20000", "18000", "완료"),
        ("2026-12-15", "쿠팡이츠", "50000", "50000", "취소"),
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["주문번호", "날짜", "채널", "총매출", "실매출", "주문상태"])
        w.writerows((i, *r) for i, r in enumerate(rows))
    h = SalesHistory.load(str(path))
    assert h.days[date(2026, 12, 15)].total == 27000  # 실매출, 취소 제외
    assert h.channel_mix() == {"delivery": 0.667, "dine_in": 0.333}
    assert h.skipped_rows == 1


def test_profile_sales_path_used_when_env_empty(tmp_path, monkeypatch):
    path = tmp_path / "s.csv"
    path.write_text("date,amount\n2026-12-15,1000\n", encoding="utf-8")
    monkeypatch.setenv("SALES_DATA_PATH", "")
    assert SalesHistory.load(fallback=str(path)).sources == [str(path)]
