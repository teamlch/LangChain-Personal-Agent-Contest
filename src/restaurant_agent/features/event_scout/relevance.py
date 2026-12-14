"""이벤트 ↔ 매장 연관성 점수와 예상 수요 영향.

같은 이벤트라도 사장님 프로필(업종·위치·영업시간·성향)에 따라 결과가 달라진다 (개인화).
LLM 이 감으로 정하지 않도록 규칙으로 계산하고, 근거(reasons)를 함께 돌려준다.

사용하는 프로필 preferences (없으면 기본값):
  business_hours   "16:00-24:00"  영업시간. 이벤트 시각이 안 맞으면 영향 감소
  scan_days_ahead  7              며칠 앞까지 볼지
  min_relevance    0.4            이 점수 미만이면 알리지 않음
  risk_tolerance   "보수적"/"보통"/"공격적"  예상 증감 폭 조정
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta

from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.event_scout.discovery import Region

# 카테고리별 기본 수요 영향(%) — 업종 친화도 1.0, 같은 동네, 영업시간 안일 때
BASE_IMPACT = {
    "sports": 30.0,
    "festival": 20.0,
    "holiday": 15.0,
    "weather": 10.0,
    "hype": 40.0,
    "local_change": -15.0,  # 도로 통제·공사는 보통 손님을 줄인다
    "other": 10.0,
}

# 업종 키워드 → 카테고리별 친화도 (0~1)
AFFINITY_TABLE: list[tuple[tuple[str, ...], dict[str, float]]] = [
    (
        ("치킨", "호프", "맥주", "주점", "펍", "포차"),
        {"sports": 1.0, "festival": 0.7, "holiday": 0.7, "weather": 0.6, "hype": 0.9},
    ),
    (
        ("피자", "족발", "보쌈", "분식", "야식", "배달"),
        {"sports": 0.8, "festival": 0.5, "holiday": 0.7, "weather": 0.7, "hype": 0.8},
    ),
    (
        ("한식", "백반", "국밥", "찌개", "기사식당"),
        {"sports": 0.3, "festival": 0.6, "holiday": 0.5, "weather": 0.6, "hype": 0.6},
    ),
    (
        ("카페", "디저트", "베이커리", "빵"),
        {"sports": 0.2, "festival": 0.8, "holiday": 0.8, "weather": 0.5, "hype": 1.0},
    ),
]
DEFAULT_AFFINITY = 0.5
RISK_MULTIPLIER = {"보수적": 0.8, "보통": 1.0, "공격적": 1.2}
NATIONWIDE_MARKERS = ("전국", "중계", "국가대표", "A매치", "온라인")


@dataclass
class Relevance:
    score: float
    demand_impact_pct: float
    should_notify: bool
    confidence: float
    peak_hours: str
    reasons: list[str] = field(default_factory=list)
    prep_hints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _prefs(profile: OwnerProfile) -> dict:
    p = profile.preferences
    return {
        "business_hours": str(p.get("business_hours", "16:00-24:00")),
        "scan_days_ahead": int(p.get("scan_days_ahead", 7)),
        "min_relevance": float(p.get("min_relevance", 0.4)),
        "risk_tolerance": str(p.get("risk_tolerance", "보통")),
    }


def affinity(cuisine: str, category: str) -> tuple[float, str]:
    for keywords, table in AFFINITY_TABLE:
        if any(k in cuisine for k in keywords):
            if category in table:
                hit = next(k for k in keywords if k in cuisine)
                return table[category], f"업종({hit})과 {category} 친화도 {table[category]}"
    return (
        DEFAULT_AFFINITY if category != "local_change" else 1.0,
        f"업종 친화도 기본값({category})",
    )


def region_factor(
    profile: OwnerProfile, category: str, location: str, title: str
) -> tuple[float, str]:
    if category == "holiday":
        return 1.0, "공휴일은 지역 무관"
    text = f"{location} {title}"
    if category in ("sports", "hype") and any(m in text for m in NATIONWIDE_MARKERS):
        return 1.0, "전국 단위(중계·온라인) 이벤트"
    region = Region.parse(profile.region)
    if region.neighborhood and (region.neighborhood in text or region.neighborhood_short in text):
        return 1.0, f"매장과 같은 동네({region.neighborhood})"
    if region.district and region.district in text:
        return 0.8, f"같은 구({region.district})"
    if region.city and region.city in text:
        return 0.4, f"같은 시({region.city}), 거리 있음"
    if not location.strip():
        return 0.5, "위치 불명"
    return 0.1, f"다른 지역({location})"


def _parse_hours(spec: str) -> tuple[int, int]:
    a, b = spec.split("-")
    return int(a.split(":")[0]), int(b.split(":")[0]) or 24


def hours_factor(profile: OwnerProfile, start: datetime, all_day: bool) -> tuple[float, str]:
    if all_day or start.time() == time(0, 0):
        return 1.0, "종일 이벤트"
    spec = _prefs(profile)["business_hours"]
    try:
        open_h, close_h = _parse_hours(spec)
    except ValueError:
        return 1.0, "영업시간 형식 오류, 보정 안 함"
    h = start.hour
    if open_h <= h < close_h:
        return 1.0, f"{start:%H:%M} 시작 = 영업시간({spec}) 안"
    if open_h - 2 <= h < open_h:
        return 0.8, f"{start:%H:%M} 시작, 오픈 직전 → 이후 유입"
    return 0.4, f"{start:%H:%M} 시작 = 영업시간({spec}) 밖 (포장·다음날 영향 정도)"


def time_factor(days_ahead: int, window: int) -> tuple[float, str]:
    if days_ahead < 0:
        return 0.0, "이미 지난 일정"
    if days_ahead <= window:
        return 1.0, f"{days_ahead}일 후 (탐색 범위 {window}일 안)"
    decay = max(0.3, 1 - (days_ahead - window) / (window * 2))
    return round(decay, 2), f"{days_ahead}일 후 (범위 밖, 미리 알아두기)"


def score_event(
    profile: OwnerProfile,
    title: str,
    category: str,
    start: datetime,
    today: date,
    location: str = "",
    end: datetime | None = None,
    all_day: bool = False,
    hype_score: float | None = None,
    source_count: int = 1,
) -> Relevance:
    prefs = _prefs(profile)
    reasons: list[str] = []

    aff, r = affinity(profile.cuisine, category)
    reasons.append(r)
    reg, r = region_factor(profile, category, location, title)
    reasons.append(r)
    hrs, r = hours_factor(profile, start, all_day)
    reasons.append(r)
    tf, r = time_factor((start.date() - today).days, prefs["scan_days_ahead"])
    reasons.append(r)

    score = aff * reg * hrs * tf
    if category == "hype":
        hs = 0.5 if hype_score is None else hype_score
        score *= 0.5 + hs  # 화제성이 높을수록 가산 (최대 1.5배)
        reasons.append(f"화제성 점수 {hs}")
    score = round(min(score, 1.0), 2)

    risk = RISK_MULTIPLIER.get(prefs["risk_tolerance"], 1.0)
    impact = BASE_IMPACT.get(category, 10.0) * aff * reg * hrs * risk
    if category == "hype" and hype_score is not None:
        impact *= hype_score * 1.5
    impact = round(impact, 0)
    if risk != 1.0:
        reasons.append(f"성향 '{prefs['risk_tolerance']}' → 예상 증감 ×{risk}")

    confidence = round(min(0.4 + 0.15 * source_count, 0.95), 2)
    should_notify = score >= prefs["min_relevance"] and abs(impact) >= 5
    if not should_notify:
        reasons.append(f"알림 기준 미달 (점수 {score} < {prefs['min_relevance']} 또는 영향 미미)")

    peak = ""
    if not all_day and start.time() != time(0, 0):
        peak_end = (end or start + timedelta(hours=2)) + timedelta(hours=1)
        peak = f"{(start - timedelta(hours=1)):%H:%M}-{peak_end:%H:%M}"

    hints = []
    if impact >= 15:
        hints += [f"주요 식자재 평소 대비 {impact:+.0f}% 발주 검토", "피크 시간 인력 보강 검토"]
    elif impact <= -10:
        hints += [f"발주량 {impact:+.0f}% 축소 검토", "해당 시간대 배달·포장 홍보 검토"]

    return Relevance(score, impact, should_notify, confidence, peak, reasons, hints)
