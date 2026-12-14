"""하이프(갑자기 뜨는 것) 감지.

두 신호를 합친다.
1. 네이버 데이터랩 검색량: 최근 3일 평균 / 그 전 4주 평균 (급등 배수)
2. 최근 3일 안에 올라온 블로그·카페 글 수 (네이버, 다음 키가 있으면 다음도)

인스타그램·틱톡은 공식 검색 API 가 없어 직접 보지 못한다 (알려진 한계).
대신 SNS 화제가 블로그·카페·검색량으로 번지는 것을 잡는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

from restaurant_agent.features.event_scout.search import MultiSearch, NaverDataLab

RECENT_DAYS = 3
BASELINE_DAYS = 28


def spike_ratio(series: Sequence[tuple[str, float]], recent_days: int = RECENT_DAYS) -> float:
    """최근 recent_days 평균 / 그 이전 평균. 데이터가 부족하면 1.0"""
    values = [v for _, v in series]
    if len(values) <= recent_days:
        return 1.0
    recent, base = values[-recent_days:], values[:-recent_days]
    base_avg = sum(base) / len(base)
    recent_avg = sum(recent) / len(recent)
    return round(recent_avg / max(base_avg, 1.0), 2)


def hype_score(spike: float, recent_posts: int) -> float:
    """0~1. 검색량 3배 급등이나 3일 내 글 20개면 각각 만점."""
    s = 0.6 * min(max(spike - 1, 0) / 2, 1) + 0.4 * min(recent_posts / 20, 1)
    return round(s, 2)


def level(score: float) -> str:
    return "급상승" if score >= 0.6 else "관심 증가" if score >= 0.3 else "평소 수준"


def _count_recent(results, since: datetime) -> int:
    n = 0
    for r in results:
        if r.published_at is None:
            continue
        ts = r.published_at.replace(tzinfo=None) if r.published_at.tzinfo else r.published_at
        if ts >= since:
            n += 1
    return n


def check_buzz(
    keywords: Sequence[str],
    search: MultiSearch,
    datalab: NaverDataLab | None,
    today: date,
) -> dict:
    keywords = [k for k in dict.fromkeys(keywords) if k][:5]
    since = datetime.combine(today - timedelta(days=RECENT_DAYS), datetime.min.time())
    errors: dict[str, str] = {}

    trends: dict[str, list[tuple[str, float]]] = {}
    if datalab is not None and datalab.available():
        try:
            trends = datalab.trend(
                {k: [k] for k in keywords},
                today - timedelta(days=BASELINE_DAYS + RECENT_DAYS),
                today - timedelta(days=1),
            )
        except Exception as exc:
            errors["naver_datalab"] = f"{type(exc).__name__}: {exc}"[:300]
    else:
        errors["naver_datalab"] = "NAVER_CLIENT_ID/SECRET 없음: 검색량 신호 생략"

    out = []
    for kw in keywords:
        posts = 0
        samples = []
        for vertical in ("blog", "cafe"):
            resp = search.search(kw, vertical=vertical, limit=30, engines=["naver", "daum"])
            errors.update({f"{k}({vertical})": v for k, v in resp.errors.items()})
            posts += _count_recent(resp.results, since)
            samples += [
                {"title": r.title, "url": r.url, "engine": r.engine} for r in resp.results[:2]
            ]
        spike = spike_ratio(trends.get(kw, []))
        score = hype_score(spike, posts)
        out.append(
            {
                "keyword": kw,
                "search_spike_ratio": spike,
                "recent_posts_3d": posts,
                "hype_score": score,
                "level": level(score),
                "samples": samples[:4],
            }
        )
    return {"as_of": today.isoformat(), "keywords": out, "errors": errors}
