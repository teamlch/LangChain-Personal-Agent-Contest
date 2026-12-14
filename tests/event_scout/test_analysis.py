"""검색어 계획, 날짜 단서, 하이프, 연관성 점수 테스트."""

from datetime import date, datetime, timedelta

from restaurant_agent.core.calendar import KST
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.event_scout import discovery, hype, relevance
from restaurant_agent.features.event_scout.discovery import Region
from restaurant_agent.features.event_scout.search import SearchResult

TODAY = date(2026, 12, 15)


def _profile(**prefs):
    base = {"business_hours": "16:00-24:00", "scan_days_ahead": 7, "risk_tolerance": "보통"}
    return OwnerProfile(
        owner_name="김사장",
        restaurant_name="바삭치킨 상암점",
        cuisine="치킨·호프",
        region="서울 마포구 상암동",
        goal="경기날 품절 방지",
        preferences={**base, **prefs},
        signature_menu=["후라이드", "치즈볼"],
    )


def test_region_parse():
    r = Region.parse("서울 마포구 상암동")
    assert (r.city, r.district, r.neighborhood, r.neighborhood_short) == (
        "서울",
        "마포구",
        "상암동",
        "상암",
    )


def test_plan_queries_use_profile():
    qs = discovery.plan_queries(_profile(), "festival", TODAY, TODAY + timedelta(days=20))
    assert "마포구 축제 12월 1월" in qs
    assert any("상암동" in q for q in qs)
    hype_qs = discovery.plan_queries(_profile(), "hype", TODAY, TODAY)
    assert "후라이드 유행" in hype_qs and "바삭치킨 상암점" in hype_qs


def test_extract_dates_and_times():
    text = "2026.12.20 오후 8시 킥오프, 재경기는 1월 3일 20:30"
    assert discovery.extract_dates(text, TODAY) == [date(2026, 12, 20), date(2027, 1, 3)]
    assert discovery.extract_times(text) == ["20:00", "20:30"]
    assert discovery.extract_dates("13월 40일", TODAY) == []
    assert discovery.extract_dates("12월 11~13일 마포아트센터", TODAY) == [
        date(2026, 12, 11),
        date(2026, 12, 13),
    ]
    assert discovery.extract_dates("12월 19일~21일", TODAY) == [
        date(2026, 12, 19),
        date(2026, 12, 21),
    ]


def test_candidates_filter_window():
    rs = [
        SearchResult(title="12월 20일 경기", url="https://a", engine="naver"),
        SearchResult(title="날짜 없는 기사", url="https://b", engine="naver"),
        SearchResult(title="2026.11.01 지난 행사", url="https://c", engine="naver"),
    ]
    cands = discovery.to_candidates(rs, TODAY, TODAY + timedelta(days=7))
    assert [c.in_window for c in cands] == [True, None, False]


def test_spike_and_hype_score():
    flat = [(f"d{i}", 10.0) for i in range(28)] + [("x", 10.0)] * 3
    spike = [(f"d{i}", 10.0) for i in range(28)] + [("x", 40.0)] * 3
    assert hype.spike_ratio(flat) == 1.0
    assert hype.spike_ratio(spike) == 4.0
    assert hype.hype_score(4.0, 20) == 1.0
    assert hype.hype_score(1.0, 0) == 0.0
    assert hype.level(0.7) == "급상승"


def _match_score(profile, **kw):
    args = dict(
        title="축구 국가대표 A매치 한국 vs 일본",
        category="sports",
        start=datetime(2026, 12, 20, 20, 0, tzinfo=KST),
        today=TODAY,
        location="전국 중계",
    )
    return relevance.score_event(profile, **{**args, **kw})


def test_sports_match_relevant_for_chicken_place():
    r = _match_score(_profile())
    assert r.should_notify and r.score == 1.0
    assert r.demand_impact_pct == 30
    assert r.peak_hours == "19:00-23:00"
    assert any("영업시간" in x for x in r.reasons)


def test_personalization_changes_result():
    # 같은 경기라도 백반집이면 덜 중요, 보수적 성향이면 예상 증감이 작아진다
    hansik = _profile()
    hansik.cuisine = "한식 백반"
    assert _match_score(hansik).score < _match_score(_profile()).score
    assert _match_score(_profile(risk_tolerance="보수적")).demand_impact_pct == 24
    # 새벽 경기는 영업시간 밖
    dawn = _match_score(_profile(), start=datetime(2026, 12, 20, 4, 0, tzinfo=KST))
    assert dawn.demand_impact_pct < 30


def test_far_or_past_events():
    far = relevance.score_event(
        _profile(),
        "부산 불꽃축제",
        "festival",
        datetime(2026, 12, 19, 19, tzinfo=KST),
        TODAY,
        "부산 광안리",
    )
    assert not far.should_notify
    past = _match_score(_profile(), start=datetime(2026, 12, 1, 20, tzinfo=KST))
    assert past.score == 0 and not past.should_notify


def test_local_change_is_negative():
    r = relevance.score_event(
        _profile(),
        "상암동 도로 통제",
        "local_change",
        datetime(2026, 12, 18, 18, tzinfo=KST),
        TODAY,
        "상암동",
    )
    assert r.demand_impact_pct < 0 and r.should_notify
