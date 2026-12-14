"""OpenAI 웹 검색 제공자: 인용 파싱과 '대체(fallback)' 규칙."""

from types import SimpleNamespace as NS

from restaurant_agent.features.event_scout.search import (
    MultiSearch,
    NaverSearchProvider,
    OpenAIWebSearchProvider,
)
from restaurant_agent.features.event_scout.search.openai_web import parse_response

TEXT = (
    "검색 결과입니다.\n\n"
    "[마포 유스 크리스마스 페스타] 12.19(토) 13:00~17:00 | 구립마포청소년문화의집 | 청소년 문화축제 "
    "([gukjenews.com](https://www.gukjenews.com/news/1?utm_source=openai))\n\n"
    "[월드컵공원 12월 프로그램] 2026.12.1~31 | 월드컵공원 | 생태해설 "
    "([parks.seoul.go.kr](https://parks.seoul.go.kr/a?bIdx=3875&utm_source=openai))"
)


def _ann(url, title, needle):
    i = TEXT.index(needle)
    return NS(type="url_citation", url=url, title=title, start_index=i, end_index=i + 10)


RESPONSE = NS(
    output=[
        NS(type="web_search_call"),
        NS(
            type="message",
            content=[
                NS(
                    text=TEXT,
                    annotations=[
                        _ann(
                            "https://www.gukjenews.com/news/1?utm_source=openai",
                            "유스 페스타",
                            "([gukjenews",
                        ),
                        _ann(
                            "https://parks.seoul.go.kr/a?bIdx=3875&utm_source=openai",
                            "월드컵공원",
                            "([parks",
                        ),
                        _ann(
                            "https://www.gukjenews.com/news/1?utm_source=openai",
                            "중복",
                            "([gukjenews",
                        ),
                    ],
                )
            ],
        ),
    ]
)


def test_parse_citations_into_results():
    rs = parse_response(RESPONSE, limit=10)
    assert [r.url for r in rs] == [
        "https://www.gukjenews.com/news/1",
        "https://parks.seoul.go.kr/a?bIdx=3875",
    ]
    assert rs[0].snippet.startswith("[마포 유스 크리스마스 페스타] 12.19(토) 13:00~17:00")
    assert "gukjenews.com" not in rs[0].snippet
    assert rs[0].engine == "openai"
    assert len(parse_response(RESPONSE, limit=1)) == 1


class FakeClient:
    def __init__(self):
        self.calls = []
        self.responses = self

    def create(self, **kw):
        self.calls.append(kw)
        return RESPONSE


def test_provider_calls_web_search_tool_only_for_web():
    client = FakeClient()
    p = OpenAIWebSearchProvider(client=client, model="gpt-6-luna", mode="fallback")
    assert p.search("상암 행사", vertical="news") == []
    assert len(p.search("상암 행사")) == 2
    [call] = client.calls
    assert call["model"] == "gpt-6-luna"
    assert call["tools"][0]["type"] == "web_search"
    assert "상암 행사" in call["input"]


def test_fallback_only_when_no_other_provider():
    openai = OpenAIWebSearchProvider(client=FakeClient(), mode="fallback")
    naver_off = NaverSearchProvider("", "")
    naver_on = NaverSearchProvider("id", "secret")

    assert [p.name for p in MultiSearch([naver_off, openai]).available()] == ["openai"]
    assert [p.name for p in MultiSearch([naver_on, openai]).available()] == ["naver"]
    # 직접 지정하면 대체 제공자도 쓴다
    assert [p.name for p in MultiSearch([naver_on, openai]).available(["openai"])] == ["openai"]

    always = OpenAIWebSearchProvider(client=FakeClient(), mode="always")
    assert [p.name for p in MultiSearch([naver_on, always]).available()] == ["naver", "openai"]
    off = OpenAIWebSearchProvider(client=FakeClient(), mode="off")
    assert MultiSearch([naver_off, off]).available() == []
