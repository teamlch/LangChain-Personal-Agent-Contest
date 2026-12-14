"""검색 제공자 파싱·병합 테스트. 실제 네트워크 대신 httpx.MockTransport 사용."""

import json

import httpx

from restaurant_agent.features.event_scout.search import (
    DaumSearchProvider,
    MetasearchProvider,
    MultiSearch,
    NaverDataLab,
    NaverSearchProvider,
    resolve_engines,
)

METASEARCH_JSON = [
    {
        "search_results": [
            {
                "result": {
                    "url": "https://www.example.com/match/",
                    "title": "한국 vs 일본 <b>A매치</b>",
                    "description": "12월 20일 오후 8시 킥오프",
                },
                "engines": ["google", "bing"],
                "score": 2.1,
            },
            {
                "result": {"url": "https://b.example.com", "title": "B", "description": ""},
                "engines": ["brave"],
                "score": 1,
            },
        ],
        "featured_snippet": None,
        "answer": None,
        "infobox": None,
    }
]

NAVER_NEWS = {
    "items": [
        {
            "title": "상암 &quot;불꽃&quot; <b>축제</b>",
            "originallink": "https://news.example.com/1",
            "link": "https://n.news.naver.com/1",
            "description": "2026.12.24 상암동 문화광장",
            "pubDate": "Mon, 14 Dec 2026 09:00:00 +0900",
        }
    ]
}

DAUM_WEB = {
    "meta": {"total_count": 1},
    "documents": [
        {
            "title": "A매치 <b>중계</b>",
            "contents": "한국 일본",
            "url": "https://example.com/match",
            "datetime": "2026-12-13T10:00:00.000+09:00",
        }
    ],
}


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_metasearch_parses_upstream_shape():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["accept"] = req.headers["accept"]
        return httpx.Response(200, json=METASEARCH_JSON)

    p = MetasearchProvider("http://ms:28019", client=_client(handler))
    results = p.search("A매치")
    assert "format=json" in seen["url"] and seen["accept"] == "application/json"
    assert results[0].title == "한국 vs 일본 A매치"
    assert results[0].engine == "google"
    # Bing·Brave 만 찾은 결과는 버린다
    assert [r.url for r in results] == ["https://www.example.com/match/"]
    assert p.search("x", vertical="blog") == []


def test_metasearch_403_explains_config():
    p = MetasearchProvider("http://ms", client=_client(lambda r: httpx.Response(403)))
    try:
        p.search("x")
    except RuntimeError as e:
        assert "api = true" in str(e)
    else:
        raise AssertionError


def test_naver_search_headers_and_parse():
    def handler(req: httpx.Request):
        assert req.url.path == "/v1/search/news.json"
        assert req.headers["X-Naver-Client-Id"] == "id"
        assert req.url.params["sort"] == "date"
        return httpx.Response(200, json=NAVER_NEWS)

    p = NaverSearchProvider("id", "secret", client=_client(handler))
    [r] = p.search("상암 축제", vertical="news")
    assert r.title == '상암 "불꽃" 축제'
    assert r.url == "https://news.example.com/1"
    assert r.published_at.day == 14


def test_naver_datalab_trend():
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert body["keywordGroups"][0] == {"groupName": "치즈볼", "keywords": ["치즈볼"]}
        return httpx.Response(
            200,
            json={
                "results": [{"title": "치즈볼", "data": [{"period": "2026-12-01", "ratio": 10.5}]}]
            },
        )

    lab = NaverDataLab("id", "secret", client=_client(handler))
    from datetime import date

    assert lab.trend({"치즈볼": ["치즈볼"]}, date(2026, 12, 1), date(2026, 12, 14)) == {
        "치즈볼": [("2026-12-01", 10.5)]
    }


def test_daum_auth_and_parse():
    def handler(req: httpx.Request):
        assert req.headers["Authorization"] == "KakaoAK key"
        assert req.url.path == "/v2/search/web"
        return httpx.Response(200, json=DAUM_WEB)

    [r] = DaumSearchProvider("key", client=_client(handler)).search("A매치")
    assert r.title == "A매치 중계" and r.engine == "daum"


def test_multisearch_merges_and_tolerates_failures():
    ms = MetasearchProvider(
        "http://ms", client=_client(lambda r: httpx.Response(200, json=METASEARCH_JSON))
    )
    daum = DaumSearchProvider("key", client=_client(lambda r: httpx.Response(200, json=DAUM_WEB)))
    broken = NaverSearchProvider("id", "secret", client=_client(lambda r: httpx.Response(500)))
    missing = DaumSearchProvider("")  # 키 없음 → 건너뜀
    missing.name = "daum2"

    resp = MultiSearch([ms, daum, broken, missing]).search("A매치")
    assert sorted(resp.providers_used) == ["daum", "google", "naver"]
    assert "naver" in resp.errors
    top = resp.results[0]
    assert top.engine == "google+daum"  # 같은 URL 은 합쳐지고 순위가 오른다


def test_engine_aliases():
    assert resolve_engines(["Google", "naver"]) == ["google", "naver"]
    assert resolve_engines(["metasearch"]) == ["google"]
    assert resolve_engines(None) is None
