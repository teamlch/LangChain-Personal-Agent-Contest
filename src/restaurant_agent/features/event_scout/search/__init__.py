"""검색 백엔드.

| 이름        | 엔진                          | 방식                                  | 설정                                   |
|-------------|-------------------------------|---------------------------------------|----------------------------------------|
| metasearch  | Google · Bing · Brave         | Rust metasearch2 서버 (자체 호스팅)   | METASEARCH_URL                         |
| naver       | 네이버 웹·뉴스·블로그·카페    | 네이버 공식 검색 API                  | NAVER_CLIENT_ID, NAVER_CLIENT_SECRET   |
| daum        | 다음 웹·블로그·카페·동영상    | 카카오 공식 Daum 검색 API             | KAKAO_REST_API_KEY                     |

설정이 없는 제공자는 자동으로 건너뛴다.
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

ENGINE_ALIASES = {
    # 사용자는 google/naver/daum 으로 부르지만 google 은 metasearch 제공자를 통해 온다
    "google": "metasearch",
    "bing": "metasearch",
    "brave": "metasearch",
}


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
