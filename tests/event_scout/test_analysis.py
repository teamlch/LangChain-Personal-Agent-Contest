"""검색어 계획, 날짜 단서, 하이프, 연관성 점수 테스트."""

from datetime import date, datetime, timedelta

from restaurant_agent.core.calendar import KST
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.event_scout import discovery, hype, relevance
from restaurant_agent.features.event_scout.search import SearchResult

TODAY = date(2026, 12, 15)


def _profile(**prefs):
    base = {
        "business_hours": "16:00-24:00",
        "scan_days_ahead": 7,
        "risk_tolerance": "보통",
        "channel_mix": {"delivery": 0.6, "dine_in": 0.4},
    }
    return OwnerProfile(
        owner_name="김사장",
        restaurant_name="바삭치킨 상암점",
        cuisine="치킨·호프",
        region="서울 마포구 상암동",
        goal="경기날 품절 방지",
        preferences={**base, **prefs},
        signature_menu=["후라이드", "치즈볼"],
    )


def test_plan_queries_use_profile():
    qs = discovery.plan_queries(_profile(), "local", TODAY, TODAY + timedelta(days=20))
    assert "마포구 축제 12월 1월" in qs
    assert any("상암동" in q for q in qs)
    assert discovery.plan_queries(_profile(), "venue", TODAY, TODAY) == [
        "서울월드컵경기장 12월 일정"
    ]
    game = discovery.plan_queries(_profile(), "game", TODAY, TODAY)
    assert "메이플스토리 페스티벌 2026" in game and any("e스포츠" in q for q in game)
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


def _at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=KST)


def _score(profile=None, **kw):
    kw.setdefault("start", _at(20, 20))
    kw.setdefault("end", kw["start"] + timedelta(hours=2))
    return relevance.score_event(profile or _profile(), today=TODAY, **{"title": "x", **kw})


def test_national_match_raises_both_channels_for_chicken_pub():
    r = _score(kind="national_team_match", location="TV 중계")
    # 중계: 집에서 보며 배달 + 호프에서 단체 관람
    assert r.delivery_impact_pct == 35 and r.dine_in_impact_pct == 25
    assert r.should_notify and not r.is_normal_day
    assert r.demand_impact_pct == round(0.6 * 35 + 0.4 * 25)
    assert r.peak_hours == "19:00-23:00"


def test_musical_and_exhibition_are_normal_days():
    for kind, loc in [
        ("musical_classical", "블루스퀘어, 서울 용산구"),
        ("musical_classical", "마포아트센터, 서울 마포구"),  # 같은 구여도
        ("exhibition_program", "월드컵공원, 서울 마포구 상암동"),  # 같은 동이어도
    ]:
        r = _score(kind=kind, location=loc)
        assert r.is_normal_day and not r.should_notify, (kind, loc)
        assert r.delivery_impact_pct == r.dine_in_impact_pct == r.demand_impact_pct == 0


def test_far_concert_has_no_venue_effect():
    far = _score(kind="kpop_concert", location="부산 아시아드주경기장", start=_at(20, 18))
    assert far.is_normal_day
    assert any("현장 효과 없음" in x for x in far.reasons)


def test_nearby_stadium_concert_is_dine_in_not_delivery():
    r = _score(
        kind="kpop_concert",
        location="서울월드컵경기장",
        start=_at(26, 18),
        expected_attendance=50_000,
    )
    assert r.dine_in_impact_pct >= 30  # 공연 전후 내방·포장
    assert r.delivery_impact_pct < 0  # 교통 통제로 배달 감소
    assert any("서울월드컵경기장" in x for x in r.reasons)


def test_game_festival_counts_only_with_livestream_in_dinner_hours():
    kw = dict(
        kind="game_festival", location="코엑스, 서울 강남구", start=_at(19, 13), end=_at(19, 19)
    )
    assert _score(**kw, has_broadcast=False).is_normal_day
    live = _score(**kw, has_broadcast=True)
    assert live.delivery_impact_pct > 0 and live.dine_in_impact_pct == 0  # 집에서 보며 배달
    # 매장 근처에서 열리면 현장 효과(내방)가 생긴다
    near = _score(**{**kw, "location": "서울월드컵경기장"}, has_broadcast=False)
    assert near.dine_in_impact_pct > 0


def test_esports_final_at_night_raises_delivery():
    r = _score(kind="esports_final", location="온라인", start=_at(20, 21), end=_at(21, 0))
    assert r.delivery_impact_pct >= 15 and r.should_notify


def test_dawn_broadcast_is_normal_day():
    assert _score(kind="national_team_match", start=_at(20, 4), location="TV 중계").is_normal_day


def test_rain_moves_dine_in_to_delivery():
    r = _score(kind="weather_rain_snow", start=_at(17, 0), all_day=True)
    assert r.delivery_impact_pct > 0 > r.dine_in_impact_pct


def test_personalization_changes_result():
    cafe = _profile()
    cafe.cuisine = "카페·디저트"
    pub = _score(kind="national_team_match", location="TV 중계")
    assert (
        _score(cafe, kind="national_team_match", location="TV 중계").delivery_impact_pct
        < pub.delivery_impact_pct
    )
    # 카페는 K-POP 관객 친화도가 높다
    concert = dict(kind="kpop_concert", location="서울월드컵경기장", start=_at(26, 18))
    assert _score(cafe, **concert).dine_in_impact_pct > _score(**concert).dine_in_impact_pct
    bold = _score(_profile(risk_tolerance="공격적"), kind="national_team_match", location="TV 중계")
    assert bold.delivery_impact_pct > pub.delivery_impact_pct
    # 배달 위주 매장은 같은 경기라도 합계 영향이 다르다
    hall = _score(
        _profile(channel_mix={"delivery": 0.1, "dine_in": 0.9}),
        kind="national_team_match",
        location="TV 중계",
    )
    assert hall.demand_impact_pct < pub.demand_impact_pct


def test_past_events_are_not_notified():
    r = _score(kind="national_team_match", start=_at(10, 20), location="TV 중계")
    assert not r.should_notify and r.score == 0


def test_road_closure_is_negative():
    r = _score(kind="road_closure", location="상암동 월드컵북로", start=_at(18, 0), all_day=True)
    assert r.dine_in_impact_pct < 0 and r.should_notify


def test_moving_virtual_store_changes_venue_effect():
    concert = dict(kind="kpop_concert", start=_at(26, 18), location="KSPO DOME")
    sangam = _score(**concert)
    assert sangam.is_normal_day  # 상암에서 송파는 멀다
    jamsil = _profile()
    jamsil.set_location("서울 송파구 잠실동")
    near = _score(jamsil, **concert)
    assert near.dine_in_impact_pct > 0
    assert any("15,000" in x for x in near.reasons)  # 행사장 수용 인원이 관객 수 상한
    # 검색어도 새 위치를 따른다
    assert "잠실종합운동장 주경기장 12월 일정" in discovery.plan_queries(
        jamsil, "venue", TODAY, TODAY
    )
