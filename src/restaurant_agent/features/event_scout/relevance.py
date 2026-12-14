"""이벤트가 이 매장의 '배달'과 '내방(홀·포장)'에 주는 영향.

같은 행사라도 영향이 오는 길이 다르다.
- 현장 효과: 관객이 매장 근처에 모이면 공연·경기 전후 내방·포장이 는다. 대신 교통 통제로 배달은 준다.
  → 행사장이 멀면 0 (지방 콘서트는 상암 매장에 현장 효과 없음).
- 중계 효과: TV·온라인 생중계를 집에서 보면 배달이, 호프집에서 함께 보면 내방이 는다.
  → 지역 무관. 생중계가 있을 때만.
- 생활 효과: 공휴일·비·눈처럼 지역 전체의 외출 패턴이 바뀐다.

그리고 관객층이 이 업종을 먹느냐(관객 친화도), 행사 시간이 영업시간과 겹치느냐를 곱한다.
뮤지컬·전시처럼 자극적이지 않은 행사는 영향이 작게 나오고, 기준(min_impact_pct) 미만이면 '평시'로 본다.

LLM 이 감으로 정하지 않도록 규칙으로 계산하고 근거(reasons)를 함께 돌려준다.

프로필 preferences (없으면 기본값)
  channel_mix      {"delivery": 0.6, "dine_in": 0.4}  매출 중 배달/내방 비중
  nearby_venues    직접 추가할 주변 행사장 (매장 위치의 같은 구 행사장은 core.location 이 자동으로 붙임)
  business_hours   "16:00-24:00"  (없으면 업종 설명의 "7:40~14:30" 같은 시간을 읽음)
  closed_days      ["월"]  정기 휴무 요일 — 그날 일정은 영업 영향 없음
  scan_days_ahead  7
  min_impact_pct   10     배달·내방 둘 다 이 값 미만이면 평시
  risk_tolerance   "보수적"(×0.8) / "보통" / "공격적"(×1.2)
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta

from restaurant_agent.core.location import Venue, find_venue
from restaurant_agent.core.profile import OwnerProfile


@dataclass(frozen=True)
class Kind:
    category: str
    audience: str
    desc: str
    venue_dine_in: float = 0.0  # 현장 관객(1만 명 안팎)이 매장 근처일 때 내방 증감 %
    venue_delivery: float = 0.0  # 현장 근처 배달 증감 % (교통 통제 등)
    broadcast_delivery: float = 0.0  # 생중계를 집에서 볼 때 배달 증감 %
    broadcast_dine_in: float = 0.0  # 생중계를 매장에서 함께 볼 때 내방 증감 % (호프·펍)
    home_delivery: float = 0.0  # 지역 전체 '집에 있음' 효과 → 배달
    away_dine_in: float = 0.0  # 지역 전체 외출 변화 → 내방
    broadcast_default: bool = False
    crowd_default: int = 10_000


KINDS: dict[str, Kind] = {
    "national_team_match": Kind(
        "sports",
        "sports",
        "국가대표 경기 (축구 A매치, WBC, 올림픽 결승 등)",
        venue_dine_in=30,
        venue_delivery=-5,
        broadcast_delivery=35,
        broadcast_dine_in=25,
        broadcast_default=True,
        crowd_default=40_000,
    ),
    "pro_sports_postseason": Kind(
        "sports",
        "sports",
        "프로 포스트시즌·결승 (한국시리즈, 챔피언결정전)",
        venue_dine_in=25,
        venue_delivery=-5,
        broadcast_delivery=15,
        broadcast_dine_in=12,
        broadcast_default=True,
        crowd_default=20_000,
    ),
    "pro_sports_game": Kind(
        "sports",
        "sports",
        "프로 정규시즌 경기 (중계 효과는 작음)",
        venue_dine_in=20,
        venue_delivery=-3,
        broadcast_delivery=5,
        broadcast_dine_in=5,
        crowd_default=10_000,
    ),
    "esports_final": Kind(
        "game",
        "gamers",
        "e스포츠 결승 (롤드컵, LCK 결승 등)",
        venue_dine_in=15,
        venue_delivery=-3,
        broadcast_delivery=25,
        broadcast_dine_in=10,
        broadcast_default=True,
        crowd_default=10_000,
    ),
    "game_festival": Kind(
        "game",
        "gamers",
        "게임 팬 페스티벌 (던파·메이플·파판 페스티벌 등, 보통 온라인 생중계 병행)",
        venue_dine_in=25,
        venue_delivery=-5,
        broadcast_delivery=15,
        broadcast_default=True,
        crowd_default=10_000,
    ),
    "kpop_concert": Kind(
        "concert",
        "fans",
        "대형 K-POP 콘서트 (현장 관객 수만 명)",
        venue_dine_in=40,
        venue_delivery=-8,
        broadcast_delivery=5,
        crowd_default=40_000,
    ),
    "concert": Kind(
        "concert",
        "fans",
        "일반 콘서트·페스티벌 공연",
        venue_dine_in=15,
        venue_delivery=-3,
        crowd_default=3_000,
    ),
    "musical_classical": Kind(
        "performance",
        "culture",
        "뮤지컬·연극·클래식·발레 (관객층이 다르고 공연 중엔 못 먹음)",
        venue_dine_in=5,
        crowd_default=1_000,
    ),
    "exhibition_program": Kind(
        "other",
        "culture",
        "전시·체험·강좌·소규모 프로그램 (평시와 같음)",
        venue_dine_in=2,
        crowd_default=300,
    ),
    "local_festival": Kind(
        "festival",
        "locals",
        "지역 축제·불꽃놀이·마라톤 등 현장 인파 행사",
        venue_dine_in=20,
        venue_delivery=-5,
        crowd_default=10_000,
    ),
    "public_holiday": Kind(
        "holiday",
        "general",
        "공휴일·연휴 (집에서 모임 → 배달)",
        home_delivery=20,
        away_dine_in=0,
    ),
    "weather_rain_snow": Kind(
        "weather",
        "general",
        "비·눈 (외출 감소 → 배달 증가, 내방 감소)",
        home_delivery=15,
        away_dine_in=-15,
    ),
    "road_closure": Kind(
        "local_change",
        "general",
        "매장 근처 도로 통제·공사",
        venue_dine_in=-15,
        venue_delivery=-10,
        crowd_default=3_000,
    ),
    "menu_hype": Kind("hype", "general", "매장·대표 메뉴가 SNS·검색에서 화제 (hype_score 로 계산)"),
    "other": Kind("other", "general", "기타", venue_dine_in=5, crowd_default=1_000),
}

# 업종 그룹 → 관객층별 친화도 (그 관객이 이 업종을 먹을 가능성)
CUISINE_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("chicken_pub", ("치킨", "호프", "맥주", "주점", "펍", "포차")),
    ("delivery_food", ("피자", "족발", "보쌈", "분식", "야식", "배달")),
    ("korean", ("한식", "백반", "국밥", "찌개", "기사식당")),
    ("brunch", ("브런치", "샐러드", "샌드위치", "토스트")),
    ("cafe", ("카페", "디저트", "베이커리", "빵")),
]
AUDIENCE_AFFINITY: dict[str, dict[str, float]] = {
    "chicken_pub": {"sports": 1.0, "gamers": 0.9, "fans": 0.6, "culture": 0.2, "locals": 0.7},
    "delivery_food": {"sports": 0.8, "gamers": 0.9, "fans": 0.5, "culture": 0.2, "locals": 0.5},
    "korean": {"sports": 0.3, "gamers": 0.3, "fans": 0.5, "culture": 0.4, "locals": 0.7},
    # 아침·점심 장사: 동네 주민·직장인·학부모 모임이 주 고객, 경기 관중은 거의 안 옴
    "brunch": {"sports": 0.1, "gamers": 0.2, "fans": 0.5, "culture": 0.6, "locals": 0.9},
    "cafe": {"sports": 0.2, "gamers": 0.4, "fans": 1.0, "culture": 0.8, "locals": 0.8},
}
# 중계를 '매장에서 함께 보는' 문화가 있는 업종
GROUP_VIEWING = {"chicken_pub": 1.0}
_HOURS_IN_TEXT = re.compile(r"(\d{1,2}):(\d{2})\s*[~\-–]\s*(\d{1,2}):(\d{2})")


def business_hours(profile: OwnerProfile) -> str:
    """영업시간 'HH:MM-HH:MM'. 선호에 없으면 업종 설명(예: '브런치 (아침 7:40~14:30)')에서 읽는다."""
    spec = profile.preferences.get("business_hours")
    if spec:
        return str(spec)
    m = _HOURS_IN_TEXT.search(profile.cuisine)
    if m:
        a, b, c, d = m.groups()
        return f"{int(a):02d}:{b}-{int(c):02d}:{d}"
    return "16:00-24:00"


def closed_days(profile: OwnerProfile) -> set[int]:
    """정기 휴무 요일 (0=월). preferences.closed_days: ["월"] 또는 ["monday"]."""
    out = set()
    for v in profile.preferences.get("closed_days") or []:
        v = str(v).strip().lower()
        if v and v[0] in WEEKDAYS_KO:
            out.add(WEEKDAYS_KO.index(v[0]))
        elif v[:3] in WEEKDAYS_EN:
            out.add(WEEKDAYS_EN.index(v[:3]))
    return out


WEEKDAYS_KO = "월화수목금토일"
WEEKDAYS_EN = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
RISK_MULTIPLIER = {"보수적": 0.8, "보통": 1.0, "공격적": 1.2}


def risk_multiplier(text: str) -> float:
    """성향 → 증감 배수. '품절 회피'는 넉넉히(×1.2), '폐기 최소화'는 아껴서(×0.8)."""
    if text in RISK_MULTIPLIER:
        return RISK_MULTIPLIER[text]
    if "품절" in text:
        return 1.2
    if "폐기" in text or "재고" in text:
        return 0.8
    return 1.0


@dataclass
class Relevance:
    kind: str
    category: str
    delivery_impact_pct: float
    dine_in_impact_pct: float
    demand_impact_pct: float
    is_normal_day: bool
    should_notify: bool
    score: float
    confidence: float
    peak_hours: str
    reasons: list[str] = field(default_factory=list)
    prep_hints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---- 프로필 값 ---------------------------------------------------------------------


def _prefs(profile: OwnerProfile) -> dict:
    p = profile.preferences
    mix = p.get("channel_mix") or {}
    delivery = float(mix.get("delivery", 0.5))
    dine_in = float(mix.get("dine_in", 1 - delivery))
    total = delivery + dine_in or 1.0
    return {
        "business_hours": business_hours(profile),
        "scan_days_ahead": int(p.get("scan_days_ahead", 7)),
        "min_impact_pct": float(p.get("min_impact_pct", 10)),
        "risk_tolerance": str(p.get("risk_tolerance", "보통")),
        "mix": {"delivery": delivery / total, "dine_in": dine_in / total},
    }


def cuisine_group(cuisine: str) -> str:
    for group, keywords in CUISINE_GROUPS:
        if any(k in cuisine for k in keywords):
            return group
    return "other"


def audience_affinity(cuisine: str, audience: str) -> float:
    if audience == "general":
        return 1.0
    return AUDIENCE_AFFINITY.get(cuisine_group(cuisine), {}).get(audience, 0.5)


# ---- 요인 ------------------------------------------------------------------------


def proximity(profile: OwnerProfile, location: str, title: str) -> tuple[float, str]:
    """행사장이 매장에서 얼마나 가까운가 (현장 효과에만 쓴다)."""
    loc = profile.location()
    text = f"{location} {title}"
    compact = text.replace(" ", "")
    for name in loc.nearby_venues:
        if name and name.replace(" ", "") in compact:
            return 1.0, f"매장({loc.address}) 근처 행사장({name})"
    venue = find_venue(text)
    if venue:  # 아는 행사장인데 매장 근처는 아님
        if venue.city == loc.city:
            return (
                0.1,
                f"{venue.name}({venue.district}) — 매장({loc.district})과 멀어 현장 효과 거의 없음",
            )
        return 0.0, f"{venue.name}({venue.city}) — 다른 지역 → 현장 효과 없음"
    if loc.neighborhood and (loc.neighborhood in text or loc.neighborhood_short in text):
        return 1.0, f"매장과 같은 동네({loc.neighborhood})"
    if loc.district and loc.district in text:
        return 0.5, f"같은 구({loc.district}), 조금 떨어짐"
    if not location.strip():
        return 0.3, "행사장 불명"
    if loc.city and loc.city in text:
        return 0.1, f"같은 시({loc.city})지만 멀어서 현장 효과 거의 없음"
    return 0.0, f"다른 지역({location}) → 현장 효과 없음"


def crowd_factor(
    attendance: int | None, kind: Kind, venue: Venue | None = None
) -> tuple[float, str]:
    if attendance is not None:
        n, label = attendance, f"관객 약 {attendance:,}명"
    elif venue:
        # 행사장을 알면 수용 인원이 상한 (KSPO DOME 콘서트는 1.5만 명)
        n = min(kind.crowd_default, venue.capacity)
        label = f"관객 약 {n:,}명 ({venue.name} 수용 {venue.capacity:,}명 기준)"
    else:
        n, label = kind.crowd_default, f"관객 약 {kind.crowd_default:,}명 (종류 기본값)"
    if n >= 30_000:
        return 1.5, label
    if n >= 10_000:
        return 1.2, label
    if n >= 3_000:
        return 1.0, label
    if n >= 500:
        return 0.6, label
    return 0.3, label


def _hours(spec: str) -> tuple[int, int]:
    """'07:40-14:30' → (7, 15): 여는 시는 내림, 닫는 시는 올림 (14:30 마감이면 14시대도 영업)."""
    a, b = spec.split("-")
    close_h, _, close_m = b.partition(":")
    close = int(close_h) + (1 if close_m.strip("0") else 0)
    return int(a.split(":")[0]), close or 24


def _open_at(hour: float, open_h: int, close_h: int) -> bool:
    return open_h <= hour < close_h


def venue_hours_factor(
    profile: OwnerProfile, start: datetime, end: datetime | None, all_day: bool
) -> tuple[float, str]:
    """관객은 행사 전 2시간·후 2시간에 먹는다. 그 시간이 영업시간과 겹치는 만큼."""
    if all_day or start.time() == time(0, 0):
        return 1.0, "종일 행사"
    spec = _prefs(profile)["business_hours"]
    open_h, close_h = _hours(spec)
    end = end or start + timedelta(hours=2)
    before = start.hour - 1
    after = end.hour + 1 + (24 if end.date() > start.date() else 0)
    f = 0.5 * _open_at(before, open_h, close_h) + 0.5 * _open_at(after, open_h, close_h)
    return f, f"행사 전후 시간 영업 겹침 {f:.1f} (영업 {spec})"


def broadcast_hours_factor(
    profile: OwnerProfile, start: datetime, end: datetime | None, all_day: bool
) -> tuple[float, str]:
    """중계를 보며 시켜 먹는 건 저녁·야식 시간(17시~마감)에 몰린다. 중계 시간이 그 구간과 겹치는지."""
    if all_day or start.time() == time(0, 0):
        return 1.0, "종일"
    spec = _prefs(profile)["business_hours"]
    open_h, close_h = _hours(spec)
    end = end or start + timedelta(hours=2)
    s = start.hour + start.minute / 60
    e = s + max((end - start).total_seconds() / 3600, 0.5)
    label = f"{start:%H:%M}-{end:%H:%M} 중계"

    def overlaps(lo: float, hi: float) -> bool:
        return s < hi and e > lo

    if overlaps(max(open_h, 17), close_h):
        return 1.0, f"{label} = 저녁·야식 영업시간과 겹침"
    if overlaps(open_h, close_h):
        return 0.5, f"{label} = 영업시간과 일부 겹침"
    if open_h - 2 <= s < open_h:
        return 0.6, f"{label}, 오픈 직전"
    return 0.1, f"{label} = 영업시간 밖 (새벽 경기 등)"


# ---- 계산 ------------------------------------------------------------------------


def score_event(
    profile: OwnerProfile,
    title: str,
    kind: str,
    start: datetime,
    today: date,
    location: str = "",
    end: datetime | None = None,
    all_day: bool = False,
    has_broadcast: bool | None = None,
    expected_attendance: int | None = None,
    hype_score: float | None = None,
    source_count: int = 1,
    channel_mix: dict[str, float] | None = None,
    calibration: tuple[float, str] | None = None,
) -> Relevance:
    """channel_mix: 실제 매출의 배달/내방 비중 (있으면 프로필 값 대신).
    calibration: (배수, 설명) — 지난 같은 종류 이벤트의 실제/예측 비율 (calibration.py).
    """
    k = KINDS.get(kind, KINDS["other"])
    prefs = _prefs(profile)
    if channel_mix:
        prefs["mix"] = channel_mix
    reasons = [f"종류: {k.desc}"]
    group = cuisine_group(profile.cuisine)
    aff = audience_affinity(profile.cuisine, k.audience)
    if k.audience != "general":
        reasons.append(f"관객층({k.audience})과 업종({profile.cuisine}) 친화도 {aff}")

    days_ahead = (start.date() - today).days
    delivery = dine_in = 0.0
    closed = start.weekday() in closed_days(profile) and (end is None or end.date() == start.date())

    # 현장 효과
    if k.venue_dine_in or k.venue_delivery:
        prox, r = proximity(profile, location, title)
        reasons.append(r)
        if prox > 0:
            crowd, rc = crowd_factor(expected_attendance, k, find_venue(f"{location} {title}"))
            hv, rh = venue_hours_factor(profile, start, end, all_day)
            reasons += [rc, rh]
            dine_in += k.venue_dine_in * aff * prox * crowd * hv
            delivery += k.venue_delivery * prox * crowd * (1 if hv else 0.5)

    # 중계 효과
    broadcast = k.broadcast_default if has_broadcast is None else has_broadcast
    if broadcast and (k.broadcast_delivery or k.broadcast_dine_in):
        hb, rb = broadcast_hours_factor(profile, start, end, all_day)
        reasons.append(
            f"생중계 있음 → 집에서 시청(배달){'·매장 단체 관람' if group in GROUP_VIEWING else ''}, {rb}"
        )
        delivery += k.broadcast_delivery * aff * hb
        dine_in += k.broadcast_dine_in * aff * GROUP_VIEWING.get(group, 0.3) * hb
    elif k.broadcast_delivery:
        reasons.append("생중계 확인 안 됨 → 중계 효과 없음")

    # 생활 효과
    delivery += k.home_delivery
    dine_in += k.away_dine_in

    # 화제
    if kind == "menu_hype":
        hs = 0.5 if hype_score is None else hype_score
        delivery += 40 * hs
        dine_in += 25 * hs
        reasons.append(f"화제성 점수 {hs}")

    if closed:
        delivery = dine_in = 0.0
        reasons.append(f"{WEEKDAYS_KO[start.weekday()]}요일은 정기 휴무 → 영업 영향 없음")

    risk = risk_multiplier(prefs["risk_tolerance"])
    if risk != 1.0:
        reasons.append(f"성향 '{prefs['risk_tolerance']}' → 증감 ×{risk}")
    delivery, dine_in = delivery * risk, dine_in * risk
    if calibration:
        factor, why = calibration
        delivery, dine_in = delivery * factor, dine_in * factor
        reasons.append(why)

    floor = prefs["min_impact_pct"]
    # 채널별로 아주 작은 값은 0 (평시와 구분 안 됨)
    delivery = round(delivery) if abs(delivery) >= floor / 2 else 0
    dine_in = round(dine_in) if abs(dine_in) >= floor / 2 else 0
    is_normal = max(abs(delivery), abs(dine_in)) < floor
    if is_normal:
        delivery = dine_in = 0
        reasons.append(f"배달·내방 모두 {floor:.0f}% 미만 → 평시와 같음")

    past = days_ahead < 0
    if past:
        reasons.append("이미 지난 일정")
    elif days_ahead > prefs["scan_days_ahead"]:
        reasons.append(f"{days_ahead}일 후 (탐색 범위 밖, 미리 알아두기)")

    mix = prefs["mix"]
    total = round(mix["delivery"] * delivery + mix["dine_in"] * dine_in)
    should_notify = not is_normal and not past
    score = 0.0 if past else round(min(max(abs(delivery), abs(dine_in)) / 40, 1.0), 2)
    confidence = round(min(0.4 + 0.15 * source_count, 0.95), 2)

    peak = ""
    if not all_day and start.time() != time(0, 0):
        e = end or start + timedelta(hours=2)
        if broadcast and k.broadcast_delivery:
            peak = f"{(start - timedelta(hours=1)):%H:%M}-{(e + timedelta(hours=1)):%H:%M}"
        elif dine_in:
            peak = f"{(start - timedelta(hours=2)):%H:%M}-{start:%H:%M}, {e:%H:%M}-{(e + timedelta(hours=2)):%H:%M}"

    hints = []
    if delivery >= 15:
        hints += [f"배달 {delivery:+.0f}%: 배달 인력·포장재 보강", "주요 식자재 추가 발주 검토"]
    if dine_in >= 15:
        hints += [f"내방 {dine_in:+.0f}%: 홀 인원·좌석, 포장 대기 동선 준비"]
    if delivery <= -10:
        hints.append(f"배달 {delivery:+.0f}%: 배달 지연 예상 시간 공지")
    if dine_in <= -10:
        hints.append(f"내방 {dine_in:+.0f}%: 홀 인원·발주 축소 검토")

    return Relevance(
        kind=kind if kind in KINDS else "other",
        category=k.category,
        delivery_impact_pct=float(delivery),
        dine_in_impact_pct=float(dine_in),
        demand_impact_pct=float(total),
        is_normal_day=is_normal,
        should_notify=should_notify,
        score=score,
        confidence=confidence,
        peak_hours=peak,
        reasons=reasons,
        prep_hints=hints,
    )
