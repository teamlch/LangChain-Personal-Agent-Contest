"""Google 검색: Rust 메타검색 엔진 metasearch2 (https://github.com/mat-1/metasearch2, CC0) 경유.

Bing·Brave 는 config.toml 에서 끄고, 혹시 섞여 와도 Google 결과만 남긴다. 서버 실행은 infra/metasearch/README.md 참고.

API: GET {METASEARCH_URL}/search?q=...&format=json   (config.toml 에 api = true 필요)
응답: [ { "search_results": [ {"result": {"url","title","description"}, "engines": [...], "score": f64} ],
         "featured_snippet": ..., "answer": ..., "infobox": ... } ]
업스트림이 "JSON 형태는 안정적이지 않다"고 밝혔으므로 파싱은 방어적으로 한다.

주의: metasearch2 의 Google 엔진은 언어 파라미터(hl/gl)를 붙이지 않는다.
한국 결과를 원하면 검색어를 한국어로 쓴다 (discovery.py 의 쿼리는 모두 한국어).
Google 은 자동화 요청을 차단할 수 있다. 차단되면 네이버 결과만으로 동작한다.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from restaurant_agent.features.event_scout.search.base import SearchResult, Vertical, clean_text


class MetasearchProvider:
    name = "google"

    def __init__(
        self,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ):
        self.base_url = (base_url or os.getenv("METASEARCH_URL", "")).rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)

    def available(self) -> bool:
        return bool(self.base_url)

    def search(self, query: str, vertical: Vertical = "web", limit: int = 10) -> list[SearchResult]:
        # metasearch2 는 일반 웹 검색만 지원. 뉴스/블로그 같은 세부 분류는 네이버·다음이 담당.
        if vertical not in ("web", "news"):
            return []
        resp = self.client.get(
            f"{self.base_url}/search",
            params={"q": query, "format": "json"},
            headers={"Accept": "application/json"},
        )
        if resp.status_code == 403:
            raise RuntimeError("metasearch2 API 가 꺼져 있음: config.toml 맨 위에 api = true 필요")
        resp.raise_for_status()
        return parse_metasearch(resp.json(), limit)


def parse_metasearch(
    data: Any, limit: int, only_engine: str | None = "google"
) -> list[SearchResult]:
    blocks = data if isinstance(data, list) else [data]
    out: list[SearchResult] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        for item in block.get("search_results") or []:
            r = item.get("result", item)
            url = r.get("url")
            if not url:
                continue
            engines = [str(e).lower() for e in item.get("engines") or []]
            if only_engine and engines and only_engine not in engines:
                continue
            out.append(
                SearchResult(
                    title=clean_text(r.get("title")),
                    url=url,
                    snippet=clean_text(r.get("description") or r.get("content")),
                    engine="google",
                    vertical="web",
                )
            )
            if len(out) >= limit:
                return out
    return out
