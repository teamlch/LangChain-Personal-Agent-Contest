"""검색 백엔드.

| 이름   | 엔진                        | 방식                                 | 설정                                  |
|--------|-----------------------------|--------------------------------------|---------------------------------------|
| naver  | 네이버 웹·뉴스·블로그·카페  | 네이버 공식 검색 API (기본)          | NAVER_CLIENT_ID, NAVER_CLIENT_SECRET  |
| google | Google (선택)               | Rust metasearch2 서버 (자체 호스팅)  | METASEARCH_URL (비우면 안 씀)         |
| daum   | 다음 (선택)                 | 카카오 공식 Daum 검색 API            | KAKAO_REST_API_KEY (비우면 안 씀)     |
| openai | OpenAI 내장 웹 검색 (대체)  | Responses API web_search             | OPENAI_API_KEY, OPENAI_WEB_SEARCH     |

설정이 없는 제공자는 자동으로 건너뛴다. 기본 구성은 네이버 공식 API 하나.
openai 는 비용이 커서 기본이 '대체' 모드: 다른 제공자가 하나도 없을 때만 쓴다.
"""

from __future__ import annotations

from functools import lru_cache

from restaurant_agent.core.config import Settings
from restaurant_agent.features.event_scout.search.base import (
    MultiSearch,
    SearchResponse,
    SearchResult,
    clean_text,
    merge_results,
)
from restaurant_agent.features.event_scout.search.daum import DaumSearchProvider
from restaurant_agent.features.event_scout.search.metasearch import MetasearchProvider
from restaurant_agent.features.event_scout.search.naver import NaverDataLab, NaverSearchProvider
from restaurant_agent.features.event_scout.search.openai_web import OpenAIWebSearchProvider

ENGINE_ALIASES = {"metasearch": "google"}


@lru_cache(maxsize=1)
def default_search() -> MultiSearch:
    Settings.load()  # .env 로드 (제공자들이 환경 변수에서 키를 읽음)
    return MultiSearch(
        [
            MetasearchProvider(),
            NaverSearchProvider(),
            DaumSearchProvider(),
            OpenAIWebSearchProvider(),
        ]
    )


@lru_cache(maxsize=1)
def default_datalab() -> NaverDataLab:
    return NaverDataLab()


def resolve_engines(names: list[str] | None) -> list[str] | None:
    if not names:
        return None
    return sorted({ENGINE_ALIASES.get(n.lower(), n.lower()) for n in names})


__all__ = [
    "DaumSearchProvider",
    "MetasearchProvider",
    "MultiSearch",
    "NaverDataLab",
    "NaverSearchProvider",
    "OpenAIWebSearchProvider",
    "SearchResponse",
    "SearchResult",
    "clean_text",
    "default_datalab",
    "default_search",
    "merge_results",
    "resolve_engines",
]
