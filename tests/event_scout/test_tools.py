"""기능 2 도구 테스트: 검색은 가짜 제공자, 캘린더·실행 기록은 임시 폴더."""

import dataclasses
from datetime import UTC

import pytest

from restaurant_agent.core.config import Settings
from restaurant_agent.features.event_scout import FEATURE
from restaurant_agent.features.event_scout import tools as T
from restaurant_agent.features.event_scout.search import MultiSearch, SearchResult


class FakeProvider:
    name = "naver"

    def __init__(self, results):
        self.results = results

    def available(self):
        return True

    def search(self, query, vertical="web", limit=10):
        return self.results[:limit]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TODAY", "2026-12-15")
    monkeypatch.setenv("CALENDAR_PATH", str(tmp_path / "cal.json"))
    real = Settings.load()
    monkeypatch.setattr(
        T.Settings,
        "load",
        classmethod(lambda cls: dataclasses.replace(real, runs_dir=tmp_path / "runs")),
    )
    results = [
        SearchResult(
            title="12월 20일 오후 8시 한국 일본 A매치", url="https://a.example", engine="naver"
        ),
        SearchResult(title="지난 경기 2026.11.01", url="https://b.example", engine="naver"),
    ]
    monkeypatch.setattr(T, "default_search", lambda: MultiSearch([FakeProvider(results)]))
    return tmp_path


def test_feature_contract():
    assert FEATURE.name == "event_scout"
    assert FEATURE.approval_required == ("send_owner_alert",)
    names = {t.name for t in FEATURE.tools}
    assert {"get_calendar_events", "save_calendar_event", "search_upcoming_events"} <= names


def test_search_upcoming_events_keeps_in_window(env):
    out = T.search_upcoming_events.invoke({"category": "sports"})
    assert out["window"] == ["2026-12-15", "2026-12-22"]
    assert [c["url"] for c in out["candidates"]] == ["https://a.example"]
    assert out["candidates"][0]["time_hints"] == ["20:00"]
    assert T.search_upcoming_events.invoke({"category": "nope"})["error"]


def test_save_change_and_alert_flow(env):
    args = dict(
        title="한국 vs 일본 A매치",
        kind="national_team_match",
        start="2026-12-20T20:00",
        sources=["https://a.example"],
        location="TV 중계",
    )
    first = T.save_calendar_event.invoke(args)
    assert first["action"] == "created"
    # 영향은 도구가 규칙으로 계산 (예제 프로필: 보수적 ×0.8)
    assert first["delivery_impact_pct"] == 28 and first["dine_in_impact_pct"] == 20
    assert T.save_calendar_event.invoke(args)["action"] == "unchanged"

    T.send_owner_alert.invoke({"title": "경기", "body": "준비", "event_ids": [first["event_id"]]})
    assert (env / "runs" / "alerts.jsonl").exists()
    assert len(T.list_notified_events.invoke({})["events"]) == 1

    moved = T.save_calendar_event.invoke({**args, "start": "2026-12-21T20:00"})
    assert moved["action"] == "updated" and moved["already_notified"]
    assert moved["changes"][0]["field"] == "start"
    assert len(T.list_calendar_changes.invoke({"days": 1})["changed"]) == 1


def test_normal_day_events_are_not_saved(env):
    out = T.save_calendar_event.invoke(
        {
            "title": "뮤지컬 공연",
            "kind": "musical_classical",
            "start": "2026-12-19T19:30",
            "location": "마포아트센터, 서울 마포구",
            "sources": ["https://m.example"],
        }
    )
    assert out["action"] == "skipped_normal_day"
    assert T.get_store().query() == []


def test_score_tool_uses_profile(env):
    out = T.score_event_relevance.invoke(
        {
            "title": "A매치",
            "kind": "national_team_match",
            "start": "2026-12-20T20:00",
            "location": "TV 중계",
        }
    )
    # 예제 프로필: risk_tolerance=보수적 → ×0.8, channel_mix 배달 0.6 / 내방 0.4
    assert out["should_notify"]
    assert (out["delivery_impact_pct"], out["dine_in_impact_pct"]) == (28, 20)
    assert out["demand_impact_pct"] == round(0.6 * 28 + 0.4 * 20)


def test_bad_values_return_error_instead_of_crashing(env):
    bad = T.save_calendar_event.invoke(
        {"title": "x", "kind": "spaceship_launch", "start": "2026-12-20T20:00", "sources": []}
    )
    assert "error" in bad
    assert "error" in T.score_event_relevance.invoke(
        {"title": "x", "kind": "national_team_match", "start": "내일"}
    )
    assert "error" in T.score_event_relevance.invoke(
        {"title": "x", "kind": "spaceship_launch", "start": "2026-12-20"}
    )


def test_pending_alerts_cover_new_and_changed_events_once(env):
    from datetime import datetime, timedelta

    since = datetime.now(UTC) - timedelta(seconds=1)
    args = dict(
        title="한국 vs 일본 A매치",
        kind="national_team_match",
        start="2026-12-20T20:00",
        sources=["https://a.example"],
        location="TV 중계",
    )
    saved = T.save_calendar_event.invoke(args)
    [followup] = T.pending_alerts(since)
    assert followup.name == "send_owner_alert" and followup.args["event_ids"] == [saved["event_id"]]
    assert "배달은 28%" in followup.args["body"] or "배달이 28%" in followup.args["body"]
    assert "친화도" not in followup.args["body"]

    followup.execute()
    assert T.pending_alerts(since) == []  # 알렸으면 다시 묻지 않음

    # 이전 실행에서 기록된 일정은 대상 아님
    later = datetime.now(UTC)
    assert T.pending_alerts(later) == []
    # 날짜가 바뀌면 다시 알림 대상
    T.save_calendar_event.invoke({**args, "start": "2026-12-21T20:00"})
    [changed] = T.pending_alerts(later)
    assert "(변경)" in changed.args["body"]
