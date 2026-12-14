"""기능 2 도구 테스트: 검색은 가짜 제공자, 캘린더·실행 기록은 임시 폴더."""

import dataclasses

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
        category="sports",
        start="2026-12-20T20:00",
        sources=["https://a.example"],
        demand_impact_pct=30,
        relevance_score=1.0,
        location="전국 중계",
    )
    first = T.save_calendar_event.invoke(args)
    assert first["action"] == "created"
    assert T.save_calendar_event.invoke(args)["action"] == "unchanged"

    T.send_owner_alert.invoke({"title": "경기", "body": "준비", "event_ids": [first["event_id"]]})
    assert (env / "runs" / "alerts.jsonl").exists()
    assert len(T.list_notified_events.invoke({})["events"]) == 1

    moved = T.save_calendar_event.invoke({**args, "start": "2026-12-21T20:00"})
    assert moved["action"] == "updated" and moved["already_notified"]
    assert moved["changes"][0]["field"] == "start"
    assert len(T.list_calendar_changes.invoke({"days": 1})["changed"]) == 1


def test_score_tool_uses_profile(env):
    out = T.score_event_relevance.invoke(
        {
            "title": "A매치",
            "category": "sports",
            "start": "2026-12-20T20:00",
            "location": "전국 중계",
        }
    )
    # 예제 프로필은 risk_tolerance=보수적 → 30 × 0.8
    assert out["should_notify"] and out["demand_impact_pct"] == 24


def test_bad_values_return_error_instead_of_crashing(env):
    bad = T.save_calendar_event.invoke(
        {
            "title": "x",
            "category": "concert",  # 없는 카테고리
            "start": "2026-12-20T20:00",
            "sources": [],
            "demand_impact_pct": 10,
            "relevance_score": 0.5,
        }
    )
    assert "error" in bad
    assert "error" in T.score_event_relevance.invoke(
        {"title": "x", "category": "sports", "start": "내일"}
    )
    assert "error" in T.score_event_relevance.invoke(
        {"title": "x", "category": "concert", "start": "2026-12-20"}
    )
