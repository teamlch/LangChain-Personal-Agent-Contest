"""매장 위치 (공용).

데모 매장은 가상이라 위치를 바꿔가며 시연할 수 있어야 한다.
- 프로필 region ("서울 마포구 상암동") 을 시·구·동으로 나누고
- 내장 행사장 목록에서 같은 구의 경기장·공연장을 '주변 행사장'으로 자동 연결한다.
  (프로필 preferences.nearby_venues 에 적은 것은 그대로 우선)
- .env 의 STORE_REGION 으로 프로필 파일을 고치지 않고 위치만 바꿀 수 있다.
  CLI: restaurant-agent store show / restaurant-agent store set-location "부산 연제구 거제동"

이벤트 탐색(현장 효과), 발주·근무표(지역 날씨·행사) 등 위치가 필요한 기능은 여기서 읽는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

_METROS = ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "제주")


@dataclass(frozen=True)
class Venue:
    name: str
    city: str
    district: str
    neighborhood: str
    kind: str  # stadium / ballpark / arena / exhibition / theater
    capacity: int
    aliases: tuple[str, ...] = ()

    def matches(self, text: str) -> bool:
        t = text.replace(" ", "")
        return any(n.replace(" ", "") in t for n in (self.name, *self.aliases))


# 관객 1천 명 이상 주요 행사장 (필요하면 추가). 수용 인원은 대략치.
VENUES: tuple[Venue, ...] = (
    Venue("서울월드컵경기장", "서울", "마포구", "상암동", "stadium", 66_000, ("상암월드컵경기장",)),
    Venue(
        "잠실종합운동장 주경기장",
        "서울",
        "송파구",
        "잠실동",
        "stadium",
        69_000,
        ("잠실주경기장", "잠실올림픽주경기장"),
    ),
    Venue("잠실야구장", "서울", "송파구", "잠실동", "ballpark", 24_000),
    Venue("잠실실내체육관", "서울", "송파구", "잠실동", "arena", 11_000),
    Venue(
        "KSPO DOME", "서울", "송파구", "방이동", "arena", 15_000, ("올림픽체조경기장", "케이스포돔")
    ),
    Venue("올림픽공원 핸드볼경기장", "서울", "송파구", "방이동", "arena", 5_000, ("핸드볼경기장",)),
    Venue("고척스카이돔", "서울", "구로구", "고척동", "ballpark", 17_000, ("고척돔",)),
    Venue("코엑스", "서울", "강남구", "삼성동", "exhibition", 10_000, ("COEX",)),
    Venue("블루스퀘어", "서울", "용산구", "한남동", "theater", 1_700),
    Venue("예술의전당", "서울", "서초구", "서초동", "theater", 2_500),
    Venue("세종문화회관", "서울", "종로구", "세종로", "theater", 3_000),
    Venue("인스파이어 아레나", "인천", "중구", "운서동", "arena", 15_000),
    Venue("인천SSG랜더스필드", "인천", "미추홀구", "문학동", "ballpark", 23_000, ("문학야구장",)),
    Venue("킨텍스", "경기", "고양시", "대화동", "exhibition", 20_000, ("KINTEX",)),
    Venue("고양종합운동장", "경기", "고양시", "대화동", "stadium", 41_000),
    Venue("탄천종합운동장", "경기", "성남시", "야탑동", "stadium", 16_000, ("성남종합운동장",)),
    Venue("성남아트센터", "경기", "성남시", "야탑동", "theater", 1_800),
    Venue("수원월드컵경기장", "경기", "수원시", "우만동", "stadium", 44_000),
    Venue("수원KT위즈파크", "경기", "수원시", "조원동", "ballpark", 20_000),
    Venue(
        "부산아시아드주경기장", "부산", "연제구", "거제동", "stadium", 53_000, ("아시아드주경기장",)
    ),
    Venue("사직야구장", "부산", "동래구", "사직동", "ballpark", 23_000),
    Venue("벡스코", "부산", "해운대구", "우동", "exhibition", 10_000, ("BEXCO",)),
    Venue(
        "대구삼성라이온즈파크", "대구", "수성구", "연호동", "ballpark", 24_000, ("라이온즈파크",)
    ),
    Venue("대구스타디움", "대구", "수성구", "대흥동", "stadium", 66_000),
    Venue("광주기아챔피언스필드", "광주", "북구", "임동", "ballpark", 20_000, ("챔피언스필드",)),
    Venue("대전한화생명볼파크", "대전", "중구", "부사동", "ballpark", 20_000),
    Venue("창원NC파크", "경남", "창원시", "양덕동", "ballpark", 22_000),
)


@dataclass(frozen=True)
class StoreLocation:
    address: str
    city: str
    district: str
    neighborhood: str
    nearby_venues: tuple[str, ...] = field(default_factory=tuple)

    @property
    def neighborhood_short(self) -> str:
        """'상암동' → '상암' (검색·매칭용)"""
        n = self.neighborhood
        return n[:-1] if len(n) > 2 and n.endswith(("동", "읍", "면")) else n

    def venues(self) -> list[Venue]:
        return [v for v in VENUES if v.name in self.nearby_venues]

    def to_dict(self) -> dict:
        return {
            "address": self.address,
            "city": self.city,
            "district": self.district,
            "neighborhood": self.neighborhood,
            "nearby_venues": list(self.nearby_venues),
        }


def parse_address(text: str) -> tuple[str, str, str]:
    """'서울 마포구 상암동' → ('서울', '마포구', '상암동'). '서울특별시'·'경기도'도 줄여서."""
    tokens = text.split()
    city = ""
    for t in tokens:
        short = next((m for m in _METROS if t.startswith(m)), "")
        if short:
            city = short
            break
        if t.endswith("도") and len(t) <= 4:
            city = t[:-1] if len(t) > 2 else t
            break
    # 구(자치구) 가 있으면 구, 없으면 시·군 (예: 경기 고양시 일산서구 → 고양시)
    district = next((t for t in tokens if t.endswith("구") and t != city), "")
    city_level = next(
        (t for t in tokens if t.endswith(("시", "군")) and not t.startswith(_METROS)), ""
    )
    if city_level:
        district = city_level  # 일반시의 구는 시 단위로 묶는다 (일산서구 킨텍스 → 고양시)
    neighborhood = next((t for t in tokens if t.endswith(("동", "읍", "면", "가"))), "")
    return city or (tokens[0] if tokens else ""), district, neighborhood


def auto_nearby_venues(city: str, district: str) -> list[str]:
    return [v.name for v in VENUES if district and v.district == district and v.city == city]


def resolve_location(address: str, manual_venues: list[str] | None = None) -> StoreLocation:
    city, district, neighborhood = parse_address(address)
    venues = list(dict.fromkeys([*(manual_venues or []), *auto_nearby_venues(city, district)]))
    return StoreLocation(address, city, district, neighborhood, tuple(venues))


def find_venue(text: str) -> Venue | None:
    return next((v for v in VENUES if v.matches(text)), None)
