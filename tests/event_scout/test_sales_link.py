"""가상 매출 데이터 연계: 기능 1 데이터를 읽기만 하고, 형식이 달라도 견디는지."""

from datetime import date, datetime
from pathlib import Path

import pytest

from restaurant_agent.core.calendar import KST, CalendarEvent, CalendarStore
from restaurant_agent.features.event_scout import calibration
from restaurant_agent.features.event_scout.sales_link import SalesHistory, won

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "sales_channels.csv"


def test_reads_sales_ordering_example_whatever_its_format():
    """기능 1 의 예제 매출을 읽을 수 있어야 한다. 형식(채널 열 유무 등)은 기능 1 이 바꿀 수 있으니 가정하지 않는다."""
    s = SalesHistory.load(str(ROOT / "data/examples/sales_ordering/sales*.csv"))
    assert s is not None and len(s.days) >= 1, (
        "기능 1 매출 파일에서 날짜·금액 열을 못 찾음 → sales_link._ALIASES 확인"
    )
    summary = s.summary()
    assert summary["avg_daily_sales"] > 0
    mix = s.channel_mix()
    assert mix is None or abs(mix["delivery"] + mix["dine_in"] - 1) < 0.01


def test_no_channel_column_is_fine(tmp_path):
    f = tmp_path / "s.csv"
    f.write_text(
        "date,menu,qty,unit_price,amount\n2026-12-14,후라이드,38,20000,760000\n", encoding="utf-8"
    )
    s = SalesHistory.load(str(f))
    assert not s.has_channel and s.channel_mix() is None and s.top_menus(1) == ["후라이드"]


def test_korean_headers_channels_and_qty_price(tmp_path):
    s = SalesHistory.load(str(FIXTURE))
    assert s.has_channel
    mix = s.channel_mix()
    assert 0.5 < mix["delivery"] < 0.7 and abs(mix["delivery"] + mix["dine_in"] - 1) < 0.01
    # 금요일 평소 매출 > 월요일
    assert s.baseline(date(2026, 12, 11)).total > s.baseline(date(2026, 12, 7)).total
    # 이벤트 날(11/6 금, 실제 +30%) 을 평소 금요일과 비교
    up = s.uplift(date(2026, 11, 6), exclude={date(2026, 11, 20)})
    assert 25 < up["total"] < 35 and up["delivery"] is not None


def test_missing_or_unreadable_files_mean_no_link(tmp_path):
    assert SalesHistory.load(str(tmp_path / "none.csv")) is None
    bad = tmp_path / "bad.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    assert SalesHistory.load(str(bad)) is None
    # 여러 파일 중 읽히는 것만
    assert SalesHistory.load(f"{bad},{FIXTURE}").sources == [str(FIXTURE)]


def test_won():
    assert won(1_234_567) == "약 123만원"
    assert won(-123_000) == "약 12만원"


def _event(title, day, predicted):
    return CalendarEvent(
        title=title,
        category="sports",
        kind="national_team_match",
        start=datetime(day.year, day.month, day.day, 20, tzinfo=KST),
        demand_impact_pct=predicted,
        delivery_impact_pct=predicted,
        dine_in_impact_pct=predicted,
        created_by="event_scout",
    )


def test_calibration_from_past_events(tmp_path):
    s = SalesHistory.load(str(FIXTURE))
    store = CalendarStore(tmp_path / "c.json")
    for title, d in [("A매치 1", date(2026, 11, 6)), ("A매치 2", date(2026, 11, 20))]:
        store.upsert(_event(title, d, 20))
    results = calibration.outcomes(s, store.query(), today=date(2026, 12, 15))
    assert len(results) == 2 and all(o.ratio > 1.3 for o in results)
    factor, why = calibration.factor_for("national_team_match", results)
    assert factor == 1.5  # 실제가 예측보다 커서 상한까지
    assert "2건" in why
    assert calibration.factor_for("kpop_concert", results) is None  # 표본 없음
    assert calibration.accuracy(results)["events_compared"] == 2


@pytest.fixture
def tools_env(tmp_path, monkeypatch):
    import dataclasses

    from restaurant_agent.features.event_scout import tools as T

    monkeypatch.setenv("AGENT_TODAY", "2026-12-15")
    monkeypatch.setenv("CALENDAR_PATH", str(tmp_path / "cal.json"))
    monkeypatch.setenv("SALES_DATA_PATH", str(FIXTURE))
    real = T.Settings.load()
    monkeypatch.setattr(
        T.Settings,
        "load",
        classmethod(lambda cls: dataclasses.replace(real, runs_dir=tmp_path / "runs")),
    )
    return T


def test_score_uses_sales_mix_amount_and_calibration(tools_env):
    T = tools_env
    args = {
        "title": "A매치",
        "kind": "national_team_match",
        "start": "2026-12-18T20:00",
        "location": "TV 중계",
    }
    before = T.score_event_relevance.invoke(args)
    assert any("매출 데이터의 배달/내방 비중" in r for r in before["reasons"])
    assert any("평소 금요일 매출" in r and "만원" in r for r in before["reasons"])
    assert any("후라이드" in h for h in before["prep_hints"])

    # 지난 A매치 2건이 예측(20%)보다 크게 나왔던 기록 → 다음 예측 상향
    store = T.get_store()
    for title, d in [("지난 A매치 1", date(2026, 11, 6)), ("지난 A매치 2", date(2026, 11, 20))]:
        store.upsert(_event(title, d, 20))
    after = T.score_event_relevance.invoke(args)
    assert after["delivery_impact_pct"] > before["delivery_impact_pct"]
    assert any("보정" in r for r in after["reasons"])

    review = T.review_event_predictions.invoke({})
    assert review["events_compared"] == 2 and review["by_kind"]["national_team_match"] == 1.5

    ctx = T.get_sales_context.invoke({"date_str": "2026-12-18"})
    assert ctx["available"] and ctx["baseline"]["weekday"] == "금" and ctx["channel_mix"]


def test_without_sales_data_falls_back_to_profile(tools_env, monkeypatch, tmp_path):
    T = tools_env
    monkeypatch.setenv("SALES_DATA_PATH", str(tmp_path / "none.csv"))
    assert T.get_sales_context.invoke({})["available"] is False
    out = T.score_event_relevance.invoke(
        {
            "title": "A매치",
            "kind": "national_team_match",
            "start": "2026-12-18T20:00",
            "location": "TV 중계",
        }
    )
    assert not any("매출" in r for r in out["reasons"])
