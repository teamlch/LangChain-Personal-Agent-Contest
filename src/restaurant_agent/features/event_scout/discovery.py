"""이벤트 후보 찾기: 프로필 기반 검색어 만들기, 검색 결과에서 날짜 단서 뽑기.

검색 결과 → 구체적인 이벤트(이름·일시·장소)로 정리하는 일은 LLM(서브에이전트)이 하고,
여기서는 그 판단을 돕는 재료(검색어, 날짜 단서, 기간 필터)만 만든다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.event_scout.search import MultiSearch, SearchResult

# 검색 묶음. 여기서 찾은 후보는 relevance.KINDS 의 세부 종류로 분류해 영향을 계산한다.
CATEGORIES = ("sports", "concert", "game", "venue", "local", "holiday", "local_change", "hype")

# 게임 팬 행사: 매년 비슷한 시기에 열리는 대형 팬 페스티벌 (필요하면 추가)
GAME_FESTIVALS = ("던전앤파이터 페스티벌", "메이플스토리 페스티벌", "파이널판타지14 팬페스티벌")

QUERY_TEMPLATES: dict[str, list[str]] = {
    "sports": [
        "축구 국가대표 경기 일정 {months}",
        "야구 국가대표 경기 일정 {months}",
        "{months} 스포츠 중계 일정 결승",
    ],
    "concert": [
        "{months} 대형 콘서트 일정 아이돌",
        "{months} 콘서트 온라인 생중계",
        "{city} {months} 스타디움 콘서트",
    ],
    "game": [
        "{months} 게임 페스티벌 일정",
        "{game_festival} {year}",
        "{months} e스포츠 결승 일정",
    ],
    "venue": [
        "{venue} {months} 일정",
    ],
    "local": [
        "{district} 축제 {months}",
        "{neighborhood} 행사 {months}",
    ],
    "holiday": [
        "{year}년 {months} 공휴일 연휴",
    ],
    "local_change": [
        "{neighborhood} 도로 통제 {months}",
        "{neighborhood} 공사 {months}",
        "{district} 행사 취소 연기",
    ],
    "hype": [
        "요즘 뜨는 {cuisine} 메뉴",
        "{menu} 유행",
        "{restaurant}",
    ],
}


@dataclass(frozen=True)
class Region:
    city: str
    district: str
    neighborhood: str

    @classmethod
    def parse(cls, text: str) -> Region:
        """'서울 마포구 상암동' → Region('서울', '마포구', '상암동')"""
        tokens = text.split()
        city = next((t for t in tokens if t.endswith(("시", "도")) or t in _METROS), "")
        district = next((t for t in tokens if t.endswith(("구", "군"))), "")
        neighborhood = next((t for t in tokens if t.endswith(("동", "읍", "면", "가"))), "")
        return cls(city or (tokens[0] if tokens else ""), district, neighborhood)

    @property
    def neighborhood_short(self) -> str:
        """'상암동' → '상암' (검색 결과에서 동 이름 없이 쓰이는 경우가 많음)"""
        return re.sub(r"(\d+)?(동|읍|면|가)$", "", self.neighborhood)

    def terms(self) -> list[str]:
        return [
            t for t in (self.neighborhood, self.neighborhood_short, self.district, self.city) if t
        ]


_METROS = {"서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "제주"}


def months_label(start: date, end: date) -> str:
    months = []
    d = start.replace(day=1)
    while d <= end:
        months.append(f"{d.month}월")
        d = (d + timedelta(days=32)).replace(day=1)
    return " ".join(dict.fromkeys(months))


def plan_queries(profile: OwnerProfile, category: str, start: date, end: date) -> list[str]:
    region = Region.parse(profile.region)
    values = {
        "months": months_label(start, end),
        "year": start.year,
        "city": region.city,
        "district": region.district or region.city,
        "neighborhood": region.neighborhood or region.district or region.city,
        "cuisine": profile.cuisine.split("·")[0],
        "restaurant": profile.restaurant_name,
    }
    venues = [str(v) for v in profile.preferences.get("nearby_venues", [])][:3]
    # 템플릿 안의 목록 자리표시자 → 펼칠 값들
    expand = {
        "{menu}": ("menu", profile.signature_menu[:2]),
        "{venue}": ("venue", venues),
        "{game_festival}": ("game_festival", list(GAME_FESTIVALS)),
    }
    out: list[str] = []
    for template in QUERY_TEMPLATES.get(category, []):
        hit = next((v for k, v in expand.items() if k in template), None)
        if hit:
            name, items = hit
            out += [template.format(**{name: item}, **values) for item in items]
        else:
            out.append(template.format(**values))
    return [" ".join(q.split()) for q in dict.fromkeys(out) if q.strip()]


# ---- 날짜 단서 ----------------------------------------------------------------

_FULL_DATE = re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*일?")
_MONTH_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")
# "12월 11~13일", "12월 11일~13일" 같은 기간 → 시작일·종료일
_MONTH_RANGE = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일?\s*[~∼\-–]\s*(\d{1,2})\s*일")
_TIME_KO = re.compile(r"(오전|오후|밤|저녁|새벽)?\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분|\s*반)?")
_TIME_HM = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def extract_dates(text: str, reference: date) -> list[date]:
    """'2026.12.20', '12월 20일' 같은 표현을 날짜로. 연도가 없으면 reference 에서 가까운 미래로 추정."""
    found: list[date] = []
    for y, m, d in _FULL_DATE.findall(text):
        if dt := _safe_date(int(y), int(m), int(d)):
            found.append(dt)

    def year_for(month: int) -> int:
        return (
            reference.year + 1 if month < reference.month - 6 else reference.year
        )  # 12월에 '1월 3일' → 내년

    for m, d in _MONTH_DAY.findall(text):
        if dt := _safe_date(year_for(int(m)), int(m), int(d)):
            found.append(dt)
    for m, d1, d2 in _MONTH_RANGE.findall(text):
        for d in (d1, d2):
            if dt := _safe_date(year_for(int(m)), int(m), int(d)):
                found.append(dt)
    return sorted(set(found))


def extract_times(text: str) -> list[str]:
    """'오후 8시', '20:30' → 'HH:MM'"""
    out = []
    for ampm, h, mnt in _TIME_KO.findall(text):
        hour = int(h)
        if ampm in ("오후", "저녁", "밤") and hour < 12:
            hour += 12
        if hour > 24:
            continue
        minute = int(mnt) if mnt else (30 if "반" in text else 0)
        out.append(f"{hour % 24:02d}:{minute:02d}")
    out += [f"{int(h):02d}:{m}" for h, m in _TIME_HM.findall(text)]
    return list(dict.fromkeys(out))


@dataclass
class Candidate:
    result: SearchResult
    dates: list[date]
    times: list[str]
    in_window: bool | None  # None = 날짜 단서 없음

    def to_dict(self) -> dict:
        r = self.result
        return {
            "title": r.title,
            "url": r.url,
            "snippet": r.snippet,
            "engine": r.engine,
            "published_at": r.published_at.isoformat() if r.published_at else None,
            "date_hints": [d.isoformat() for d in self.dates],
            "time_hints": self.times,
            "in_window": self.in_window,
        }


def to_candidates(results: list[SearchResult], start: date, end: date) -> list[Candidate]:
    out = []
    for r in results:
        text = f"{r.title} {r.snippet}"
        dates = extract_dates(text, start)
        in_window = None if not dates else any(start <= d <= end for d in dates)
        out.append(Candidate(r, dates, extract_times(text), in_window))
    # 기간 안 날짜가 있는 것 → 날짜 단서 없는 것 → 기간 밖 순서
    order = {True: 0, None: 1, False: 2}
    return sorted(out, key=lambda c: order[c.in_window])


def search_category(
    search: MultiSearch,
    profile: OwnerProfile,
    category: str,
    start: date,
    end: date,
    per_query: int = 5,
    engines: list[str] | None = None,
) -> dict:
    queries = plan_queries(profile, category, start, end)
    batches, errors, used = [], {}, set()
    verticals = ("news", "blog") if category == "hype" else ("web", "news")
    for q in queries:
        for vertical in verticals:
            resp = search.search(q, vertical=vertical, limit=per_query, engines=engines)
            batches.append(resp.results)
            used.update(resp.providers_used)
            errors.update({f"{k}({vertical})": v for k, v in resp.errors.items()})
    from restaurant_agent.features.event_scout.search import merge_results

    merged = merge_results(batches, limit=per_query * len(queries) * 2)
    candidates = [c for c in to_candidates(merged, start, end) if c.in_window is not False]
    return {
        "category": category,
        "window": [start.isoformat(), end.isoformat()],
        "queries": queries,
        "providers_used": sorted(used),
        "errors": errors,
        "candidates": [c.to_dict() for c in candidates],
    }
