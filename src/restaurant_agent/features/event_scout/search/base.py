"""검색 공통: 결과 모델, 제공자 인터페이스, 여러 제공자 동시 검색."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Literal, Protocol
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, Field

Vertical = Literal["web", "news", "blog", "cafe", "video"]

_TAG = re.compile(r"<[^>]+>")


def clean_text(text: str | None) -> str:
    """API 가 돌려주는 <b> 강조 태그와 HTML 엔티티를 제거."""
    return " ".join(html.unescape(_TAG.sub("", text or "")).split())


def normalize_url(url: str) -> str:
    """중복 판정용 URL (스킴·www·끝 슬래시·fragment 무시)."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    return urlunsplit(("", host, parts.path.rstrip("/"), parts.query, ""))


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str = ""
    published_at: datetime | None = None
    engine: str = Field(description="google / naver / daum (합쳐지면 google+naver)")
    vertical: Vertical = "web"
    score: float = 0.0


class SearchProvider(Protocol):
    name: str

    def available(self) -> bool:
        """설정(키, 주소)이 있어서 쓸 수 있는지."""

    def search(
        self, query: str, vertical: Vertical = "web", limit: int = 10
    ) -> list[SearchResult]: ...


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]
    providers_used: list[str]
    errors: dict[str, str] = Field(default_factory=dict)


class MultiSearch:
    """여러 제공자에 동시에 묻고 URL 기준으로 합친다. 한 제공자가 실패해도 나머지 결과는 돌려준다."""

    def __init__(self, providers: Sequence[SearchProvider]):
        self.providers = list(providers)

    def available(self, names: Sequence[str] | None = None) -> list[SearchProvider]:
        """쓸 수 있는 제공자. fallback 제공자(비싼 OpenAI 검색 등)는 다른 제공자가 없을 때만.
        names 로 직접 지정하면 fallback 여부와 상관없이 그 제공자를 쓴다."""
        ready = [p for p in self.providers if p.available()]
        if names is not None:
            return [p for p in ready if p.name in names]
        primary = [p for p in ready if not getattr(p, "fallback", False)]
        return primary or ready

    def search(
        self,
        query: str,
        vertical: Vertical = "web",
        limit: int = 10,
        engines: Sequence[str] | None = None,
    ) -> SearchResponse:
        return self.search_many([query], vertical=vertical, limit=limit, engines=engines)

    def search_many(
        self,
        queries: Sequence[str],
        vertical: Vertical = "web",
        limit: int = 10,
        engines: Sequence[str] | None = None,
    ) -> SearchResponse:
        """검색어 여러 개를 한꺼번에. 묶음 검색을 지원하는 제공자(OpenAI)는 요청 한 번으로,
        나머지(네이버 등 무료 API)는 검색어마다 부른다. 같은 날 같은 검색은 캐시에서."""
        from restaurant_agent.features.event_scout.search import cache, usage

        queries = [q for q in queries if q.strip()]
        label = queries[0] if len(queries) == 1 else " | ".join(queries)
        key = cache.make_key(vertical, queries, limit) + (f"|{sorted(engines)}" if engines else "")
        if (hit := cache.get(key)) is not None:
            stored, source = hit
            usage.record("+".join(stored.get("providers_used", [])) or "-", queries, source=source)
            return SearchResponse.model_validate({**stored, "query": label})

        providers = self.available(engines)
        errors: dict[str, str] = {}
        batches: list[list[SearchResult]] = []

        def run(p: SearchProvider) -> list[SearchResult]:
            if len(queries) > 1 and hasattr(p, "search_batch"):
                return p.search_batch(list(queries), vertical=vertical, limit=limit * len(queries))
            out: list[list[SearchResult]] = [
                p.search(q, vertical=vertical, limit=limit) for q in queries
            ]
            return merge_results(out, limit=limit * len(queries)) if len(out) > 1 else out[0]

        with ThreadPoolExecutor(max_workers=max(1, len(providers))) as pool:
            futures = {p.name: pool.submit(run, p) for p in providers}
            for name, fut in futures.items():
                try:
                    batches.append(fut.result())
                except Exception as exc:  # 제공자 하나의 장애가 전체를 막지 않게
                    errors[name] = f"{type(exc).__name__}: {exc}"[:300]

        response = SearchResponse(
            query=label,
            results=merge_results(batches, limit=limit * 2 * len(queries)),
            providers_used=[p.name for p in providers],
            errors=errors,
        )
        # 실패만 있고 결과가 없으면 캐시하지 않음 (다음 실행에서 다시 시도)
        if providers and (response.results or not errors):
            cache.put(key, response.model_dump(mode="json"))
        return response


def merge_results(batches: Sequence[Sequence[SearchResult]], limit: int) -> list[SearchResult]:
    """제공자별 순위를 섞는다 (reciprocal rank). 같은 URL 은 하나로 합치고 엔진 이름을 이어 붙인다."""
    merged: dict[str, SearchResult] = {}
    for batch in batches:
        for rank, r in enumerate(batch):
            key = normalize_url(r.url)
            gain = 1.0 / (rank + 1)
            if key in merged:
                cur = merged[key]
                engines = cur.engine.split("+")
                if r.engine not in engines:
                    cur.engine = "+".join([*engines, r.engine])
                cur.score += gain
                cur.published_at = cur.published_at or r.published_at
                if len(r.snippet) > len(cur.snippet):
                    cur.snippet = r.snippet
            else:
                merged[key] = r.model_copy(update={"score": gain})
    return sorted(merged.values(), key=lambda r: r.score, reverse=True)[:limit]
