"""OpenAI 내장 웹 검색 (Responses API 의 web_search 도구).

추가 키 없이 OPENAI_API_KEY 만으로 동작한다. 모델이 스스로 여러 번 검색한 뒤
결과를 한 줄씩 정리하고 출처를 인용(url_citation)한다. 인용 하나 = 검색 결과 하나로 바꾼다.

비용이 크다 (검색 도구 호출 요금 + 검색 내용이 입력 토큰으로 과금). 그래서
  - 기본은 '대체(fallback)' 모드: 네이버·Google 같은 다른 제공자가 하나도 없을 때만 쓴다.
  - 검색어 여러 개는 search_batch 로 요청 한 번에 묻는다 (카테고리당 1회).
  - 요청 하나에서 모델이 검색을 몇 번 할지 max_tool_calls 로 제한한다.
  - 호출마다 실제 검색 횟수를 usage.py 로 기록한다 (runs/search_usage.jsonl).
  OPENAI_WEB_SEARCH=fallback (기본) / always / off
  OPENAI_SEARCH_MODEL=gpt-6-luna (기본)
  OPENAI_SEARCH_MAX_CALLS=2 (요청 하나당 웹 검색 최대 횟수, 검색어 1개면 1회)
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from restaurant_agent.features.event_scout.search import usage
from restaurant_agent.features.event_scout.search.base import SearchResult, Vertical, clean_text

PROMPT = """\
검색어: {query}

웹을 검색해서 이 검색어와 관련된 결과를 최대 {limit}개 찾아라.
결과마다 한 줄로, 이 형식만 쓴다:
[제목] 날짜·시간 | 장소 | 한 줄 요약 (출처 인용)
- 날짜·시간·장소가 출처에서 확인되지 않으면 '미확인'이라고 쓴다. 추측하지 않는다.
- 같은 내용은 한 번만. 머리말·맺음말 없이 결과 줄만.
"""

BATCH_PROMPT = """검색어 목록:
{queries}

웹을 검색해서 위 검색어들과 관련된 결과를 모두 합쳐 최대 {limit}개 찾아라.
검색은 꼭 필요한 만큼만 한다 (비슷한 검색어는 한 번에 묶어서 검색).
결과마다 한 줄로, 이 형식만 쓴다:
[제목] 날짜·시간 | 장소 | 한 줄 요약 (출처 인용)
- 날짜·시간·장소가 출처에서 확인되지 않으면 '미확인'이라고 쓴다. 추측하지 않는다.
- 같은 내용은 한 번만. 머리말·맺음말 없이 결과 줄만.
"""


def count_searches(response: Any) -> int:
    """응답 안에서 모델이 실제로 한 웹 검색 횟수 (과금 단위)."""
    return sum(
        1
        for item in getattr(response, "output", []) or []
        if getattr(item, "type", "") == "web_search_call"
    )


def _strip_tracking(url: str) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.startswith("utm_")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _line_at(text: str, index: int) -> str:
    start = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    return text[start : end if end != -1 else len(text)]


def _snippet(line: str) -> str:
    """'[제목] 12.19(토) 13:00 | 장소 | 요약 ([도메인](url))' → 인용 링크를 뺀 본문"""
    cut = line.find(" ([")
    return clean_text((line[:cut] if cut != -1 else line).replace("**", ""))


def parse_response(response: Any, limit: int) -> list[SearchResult]:
    out: list[SearchResult] = []
    seen: set[str] = set()
    for item in getattr(response, "output", []) or []:
        if getattr(item, "type", "") != "message":
            continue
        for part in item.content:
            text = getattr(part, "text", "") or ""
            for ann in getattr(part, "annotations", []) or []:
                if getattr(ann, "type", "") != "url_citation":
                    continue
                url = _strip_tracking(ann.url)
                if url in seen:
                    continue
                seen.add(url)
                out.append(
                    SearchResult(
                        title=clean_text(ann.title) or url,
                        url=url,
                        snippet=_snippet(_line_at(text, ann.start_index)),
                        engine="openai",
                        vertical="web",
                    )
                )
                if len(out) >= limit:
                    return out
    return out


class OpenAIWebSearchProvider:
    name = "openai"

    def __init__(
        self, client: Any | None = None, model: str | None = None, mode: str | None = None
    ):
        self._client = client
        self.model = model or os.getenv("OPENAI_SEARCH_MODEL", "gpt-6-luna")
        self.mode = (mode or os.getenv("OPENAI_WEB_SEARCH", "fallback")).lower()
        self.max_calls = max(1, int(os.getenv("OPENAI_SEARCH_MAX_CALLS", "2") or 2))

    @property
    def fallback(self) -> bool:
        """True 면 다른 제공자가 없을 때만 쓴다 (MultiSearch 가 판단)."""
        return self.mode == "fallback"

    def available(self) -> bool:
        return self.mode != "off" and bool(self._client or os.getenv("OPENAI_API_KEY"))

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI()
        return self._client

    def search(self, query: str, vertical: Vertical = "web", limit: int = 10) -> list[SearchResult]:
        # 비용 때문에 일반 웹 검색만 처리 (뉴스·블로그 같은 세부 분류 요청은 건너뜀)
        if vertical != "web":
            return []
        return self._ask(PROMPT.format(query=query, limit=limit), [query], limit, max_calls=1)

    def search_batch(
        self, queries: list[str], vertical: Vertical = "web", limit: int = 10
    ) -> list[SearchResult]:
        """검색어 여러 개를 요청 한 번으로. 결과는 합쳐서 최대 limit 개."""
        if vertical != "web" or not queries:
            return []
        if len(queries) == 1:
            return self.search(queries[0], vertical, limit)
        listed = "\n".join(f"- {q}" for q in queries)
        return self._ask(
            BATCH_PROMPT.format(queries=listed, limit=limit),
            queries,
            limit,
            max_calls=min(self.max_calls, len(queries)),
        )

    def _ask(
        self, prompt: str, queries: list[str], limit: int, max_calls: int
    ) -> list[SearchResult]:
        response = self.client.responses.create(
            model=self.model,
            tools=[
                {
                    "type": "web_search",
                    "search_context_size": "low",
                    "user_location": {
                        "type": "approximate",
                        "country": "KR",
                        "timezone": "Asia/Seoul",
                    },
                }
            ],
            max_tool_calls=max_calls,
            reasoning={"effort": "low"},
            input=prompt,
        )
        usage.record(
            "openai",
            queries=queries,
            requests=1,
            web_search_calls=count_searches(response),
            model=self.model,
        )
        return parse_response(response, limit)
