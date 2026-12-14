"""네이버 공식 검색 API + 데이터랩 검색어 트렌드 API.

키 발급: https://developers.naver.com/apps → 애플리케이션 등록 → 사용 API 에 '검색', '데이터랩(검색어트렌드)' 추가
환경 변수: NAVER_CLIENT_ID, NAVER_CLIENT_SECRET (일 25,000회 무료)

검색: GET https://openapi.naver.com/v1/search/{webkr|news|blog|cafearticle}.json?query=&display=&sort=
트렌드: POST https://openapi.naver.com/v1/datalab/search
"""

from __future__ import annotations

import os
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from restaurant_agent.features.event_scout.search.base import SearchResult, Vertical, clean_text

BASE = "https://openapi.naver.com/v1"

_ENDPOINT: dict[str, str] = {
    "web": "webkr",
    "news": "news",
    "blog": "blog",
    "cafe": "cafearticle",
}


def _parse_date(item: dict[str, Any]) -> datetime | None:
    if item.get("pubDate"):  # 뉴스: RFC 822
        try:
            return parsedate_to_datetime(item["pubDate"])
        except (TypeError, ValueError):
            return None
    if item.get("postdate"):  # 블로그: YYYYMMDD
        try:
            return datetime.strptime(item["postdate"], "%Y%m%d")
        except ValueError:
            return None
    return None


class _NaverBase:
    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ):
        self.client_id = client_id or os.getenv("NAVER_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("NAVER_CLIENT_SECRET", "")
        self.client = client or httpx.Client(timeout=timeout)

    def available(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def headers(self) -> dict[str, str]:
        return {"X-Naver-Client-Id": self.client_id, "X-Naver-Client-Secret": self.client_secret}


class NaverSearchProvider(_NaverBase):
    name = "naver"

    def search(
        self, query: str, vertical: Vertical = "web", limit: int = 10, sort: str | None = None
    ) -> list[SearchResult]:
        endpoint = _ENDPOINT.get(vertical)
        if endpoint is None:
            return []
        params: dict[str, Any] = {"query": query, "display": min(max(limit, 1), 100)}
        # 뉴스·블로그는 최신순이 이벤트 탐지에 유리
        params["sort"] = sort or ("date" if vertical in ("news", "blog") else "sim")
        resp = self.client.get(
            f"{BASE}/search/{endpoint}.json", params=params, headers=self.headers
        )
        resp.raise_for_status()
        return [
            SearchResult(
                title=clean_text(it.get("title")),
                url=it.get("originallink") or it.get("link", ""),
                snippet=clean_text(it.get("description")),
                published_at=_parse_date(it),
                engine="naver",
                vertical=vertical,
            )
            for it in resp.json().get("items", [])
            if it.get("link") or it.get("originallink")
        ][:limit]


class NaverDataLab(_NaverBase):
    """검색어 트렌드. 값은 기간 내 최댓값을 100 으로 한 상대 지수."""

    name = "naver_datalab"

    def trend(
        self, keyword_groups: dict[str, list[str]], start: date, end: date, time_unit: str = "date"
    ) -> dict[str, list[tuple[str, float]]]:
        """{그룹명: [동의어...]} → {그룹명: [(YYYY-MM-DD, ratio), ...]}  (그룹 최대 5개)"""
        body = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "timeUnit": time_unit,
            "keywordGroups": [
                {"groupName": name, "keywords": kws[:20]}
                for name, kws in list(keyword_groups.items())[:5]
            ],
        }
        resp = self.client.post(f"{BASE}/datalab/search", json=body, headers=self.headers)
        resp.raise_for_status()
        return {
            g["title"]: [(d["period"], float(d["ratio"])) for d in g.get("data", [])]
            for g in resp.json().get("results", [])
        }
