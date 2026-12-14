"""다음 검색 (카카오 공식 Daum 검색 API).

키 발급: https://developers.kakao.com → 내 애플리케이션 → 앱 키의 'REST API 키'
환경 변수: KAKAO_REST_API_KEY

GET https://dapi.kakao.com/v2/search/{web|blog|cafe|vclip}?query=&sort=accuracy|recency&size=
헤더: Authorization: KakaoAK {REST_API_KEY}
응답: {"meta": {...}, "documents": [{"title","contents","url","datetime", ...}]}
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import httpx

from restaurant_agent.features.event_scout.search.base import SearchResult, Vertical, clean_text

BASE = "https://dapi.kakao.com/v2/search"

# 다음 API 에는 뉴스 전용 분류가 없어 웹 검색 최신순으로 대신한다
_ENDPOINT: dict[str, tuple[str, str | None]] = {
    "web": ("web", None),
    "news": ("web", "recency"),
    "blog": ("blog", "recency"),
    "cafe": ("cafe", "recency"),
    "video": ("vclip", "recency"),
}
# 엔드포인트별 size 상한
_MAX_SIZE = {"web": 50, "blog": 50, "cafe": 50, "vclip": 30}


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


class DaumSearchProvider:
    name = "daum"

    def __init__(
        self,
        rest_api_key: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ):
        self.key = rest_api_key or os.getenv("KAKAO_REST_API_KEY", "")
        self.client = client or httpx.Client(timeout=timeout)

    def available(self) -> bool:
        return bool(self.key)

    def search(self, query: str, vertical: Vertical = "web", limit: int = 10) -> list[SearchResult]:
        endpoint, sort = _ENDPOINT.get(vertical, ("web", None))
        params: dict[str, Any] = {"query": query, "size": min(max(limit, 1), _MAX_SIZE[endpoint])}
        if sort:
            params["sort"] = sort
        resp = self.client.get(
            f"{BASE}/{endpoint}", params=params, headers={"Authorization": f"KakaoAK {self.key}"}
        )
        resp.raise_for_status()
        return [
            SearchResult(
                title=clean_text(d.get("title")),
                url=d["url"],
                snippet=clean_text(d.get("contents") or d.get("author")),
                published_at=_parse_dt(d.get("datetime")),
                engine="daum",
                vertical=vertical,
            )
            for d in resp.json().get("documents", [])
            if d.get("url")
        ][:limit]
