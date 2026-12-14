"""검색 백엔드.

| 이름   | 엔진                        | 방식                                 | 설정                                  |
|--------|-----------------------------|--------------------------------------|---------------------------------------|
| google | Google                      | Rust metasearch2 서버 (자체 호스팅)  | METASEARCH_URL                        |
| naver  | 네이버 웹·뉴스·블로그·카페  | 네이버 공식 검색 API                 | NAVER_CLIENT_ID, NAVER_CLIENT_SECRET  |
| daum   | 다음 (선택)                 | 카카오 공식 Daum 검색 API            | KAKAO_REST_API_KEY (비우면 안 씀)     |

설정이 없는 제공자는 자동으로 건너뛴다. 기본 구성은 Google + 네이버.
"""

from __future__ import annotations

from functools import lru_cache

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

ENGINE_ALIASES = {"metasearch": "google"}


@lru_cache(maxsize=1)
def default_search() -> MultiSearch:
    return MultiSearch([MetasearchProvider(), NaverSearchProvider(), DaumSearchProvider()])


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
    "SearchResponse",
    "SearchResult",
    "clean_text",
    "default_datalab",
    "default_search",
    "merge_results",
    "resolve_engines",
]
