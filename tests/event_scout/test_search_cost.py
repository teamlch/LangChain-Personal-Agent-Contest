"""검색 비용 줄이기: 묶음 검색, 요청당 검색 횟수 제한, 하루 캐시, 스냅샷 재생, 사용량 기록."""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from restaurant_agent.features.event_scout import discovery
from restaurant_agent.features.event_scout.search import MultiSearch, cache, usage
from restaurant_agent.features.event_scout.search.base import SearchResult
from restaurant_agent.features.event_scout.search.naver import NaverSearchProvider
from restaurant_agent.features.event_scout.search.openai_web import (
    OpenAIWebSearchProvider,
    count_searches,
)


def _response(n_searches: int, urls: list[str]):
    text = "\n".join(f"[행사 {i}] 12/18 | 상암 | 요약" for i in range(len(urls)))
    anns = [
        SimpleNamespace(
            type="url_citation", url=u, title=f"행사 {i}", start_index=text.index(f"[행사 {i}]")
        )
        for i, u in enumerate(urls)
    ]
    return SimpleNamespace(
        output=[SimpleNamespace(type="web_search_call") for _ in range(n_searches)]
        + [SimpleNamespace(type="message", content=[SimpleNamespace(text=text, annotations=anns)])]
    )


class FakeOpenAI:
    def __init__(self, n_searches=2):
        self.calls = []
        self.responses = self
        self.n = n_searches

    def create(self, **kw):
        self.calls.append(kw)
        k = len(self.calls)
        return _response(self.n, [f"https://ex.com/{k}/a", f"https://ex.com/{k}/b"])


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TODAY", "2026-12-15")
    monkeypatch.setenv("SEARCH_CACHE", "on")
    monkeypatch.setenv("SEARCH_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("SEARCH_SNAPSHOT_DIR", str(tmp_path / "snap"))
    monkeypatch.setenv("SEARCH_USAGE_LOG", str(tmp_path / "usage.jsonl"))
    return tmp_path


def test_batch_is_one_request_with_capped_searches(env):
    client = FakeOpenAI()
    p = OpenAIWebSearchProvider(client=client, mode="fallback")
    out = p.search_batch(["상암 축제", "상암 공연", "월드컵경기장 일정", "마포 행사"], limit=8)
    assert len(client.calls) == 1 and len(out) == 2
    call = client.calls[0]
    assert call["max_tool_calls"] == 2  # 기본 상한
    assert all(q in call["input"] for q in ["상암 축제", "마포 행사"])
    # 검색어 하나는 검색 1회로 제한
    p.search("상암 축제")
    assert client.calls[1]["max_tool_calls"] == 1
    s = usage.summary()
    assert s["openai_requests"] == 2 and s["openai_web_search_calls"] == 4


def test_count_searches():
    assert count_searches(_response(3, ["https://a.com"])) == 3
    assert count_searches(SimpleNamespace(output=None)) == 0


def test_category_scan_uses_one_request_per_category(env):
    from restaurant_agent.core.config import Settings
    from restaurant_agent.core.profile import OwnerProfile

    client = FakeOpenAI()
    search = MultiSearch([NaverSearchProvider("", ""), OpenAIWebSearchProvider(client=client)])
    profile = OwnerProfile.load(Settings.load().profile_path)
    start, end = date(2026, 12, 15), date(2026, 12, 22)
    n_queries = len(discovery.plan_queries(profile, "game", start, end))
    assert n_queries > 1
    discovery.search_category(search, profile, "game", start, end)
    # web 1번 (news 는 OpenAI 가 건너뜀) — 예전에는 검색어 수만큼
    assert len(client.calls) == 1
    # 같은 날 다시 스캔하면 캐시에서 (추가 호출 없음)
    discovery.search_category(search, profile, "game", start, end)
    assert len(client.calls) == 1
    s = usage.summary()
    assert s["openai_requests"] == 1 and s["lookups_by_source"]["cache"] >= 1


def test_free_providers_still_search_each_query(env):
    class Naverish:
        name = "naver"

        def __init__(self):
            self.queries = []

        def available(self):
            return True

        def search(self, query, vertical="web", limit=10):
            self.queries.append(query)
            return [
                SearchResult(title=query, url=f"https://n.com/{len(self.queries)}", engine="naver")
            ]

    n = Naverish()
    resp = MultiSearch([n]).search_many(["a", "b", "c"], limit=5)
    assert n.queries == ["a", "b", "c"] and len(resp.results) == 3


def test_errors_are_not_cached(env):
    class Broken:
        name = "naver"
        calls = 0

        def available(self):
            return True

        def search(self, query, vertical="web", limit=10):
            Broken.calls += 1
            raise RuntimeError("일시 장애")

    m = MultiSearch([Broken()])
    assert m.search("상암").errors
    m.search("상암")
    assert Broken.calls == 2


def test_cache_is_per_day(env, monkeypatch):
    client = FakeOpenAI()
    m = MultiSearch([OpenAIWebSearchProvider(client=client)])
    m.search("상암 행사")
    m.search("상암 행사")
    assert len(client.calls) == 1
    monkeypatch.setenv("AGENT_TODAY", "2026-12-16")
    m.search("상암 행사")
    assert len(client.calls) == 2


def test_snapshot_replays_without_any_provider(env, monkeypatch):
    # 녹화: 네이버(가짜)로 검색 → 그날 캐시 → 스냅샷
    class Naverish:
        name = "naver"

        def available(self):
            return True

        def search(self, query, vertical="web", limit=10):
            return [SearchResult(title="던파 페스티벌", url="https://n.com/1", engine="naver")]

    MultiSearch([Naverish()]).search("던파 페스티벌 2026")
    path = cache.save_snapshot("2026-12-15")
    assert json.loads(path.read_text(encoding="utf-8"))

    # 심사 환경: 캐시 비우고, 키 없음 → 스냅샷에서 같은 결과, 유료 호출 없음
    monkeypatch.setenv("SEARCH_CACHE_DIR", str(env / "empty-cache"))
    client = FakeOpenAI()
    resp = MultiSearch(
        [NaverSearchProvider("", ""), OpenAIWebSearchProvider(client=client)]
    ).search("던파 페스티벌 2026")
    assert [r.title for r in resp.results] == ["던파 페스티벌"] and resp.providers_used == ["naver"]
    assert client.calls == []
    assert usage.summary()["lookups_by_source"]["snapshot"] == 1
    # 다른 날짜면 스냅샷을 쓰지 않음
    monkeypatch.setenv("AGENT_TODAY", "2026-12-20")
    MultiSearch([OpenAIWebSearchProvider(client=client)]).search("던파 페스티벌 2026")
    assert len(client.calls) == 1


def test_cache_off(env, monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE", "off")
    client = FakeOpenAI()
    m = MultiSearch([OpenAIWebSearchProvider(client=client)])
    m.search("x")
    m.search("x")
    assert len(client.calls) == 2
