import json

from restaurant_agent.core.location import find_venue, parse_address, resolve_location
from restaurant_agent.core.profile import OwnerProfile


def test_parse_address_variants():
    assert parse_address("서울 마포구 상암동") == ("서울", "마포구", "상암동")
    assert parse_address("서울특별시 송파구 잠실동") == ("서울", "송파구", "잠실동")
    assert parse_address("경기도 고양시 일산서구 대화동") == ("경기", "고양시", "대화동")
    assert parse_address("부산 연제구") == ("부산", "연제구", "")


def test_nearby_venues_follow_location():
    assert "서울월드컵경기장" in resolve_location("서울 마포구 상암동").nearby_venues
    jamsil = resolve_location("서울 송파구 잠실동").nearby_venues
    assert "잠실야구장" in jamsil and "KSPO DOME" in jamsil
    assert "서울월드컵경기장" not in jamsil
    assert resolve_location("경기 고양시 일산서구 대화동").nearby_venues[0] == "킨텍스"
    # 직접 적은 행사장이 먼저, 중복 없이
    loc = resolve_location("서울 마포구 상암동", ["상암 DMC", "서울월드컵경기장"])
    assert loc.nearby_venues == ("상암 DMC", "서울월드컵경기장")
    assert loc.neighborhood_short == "상암"


def test_find_venue_by_alias():
    assert find_venue("고척돔 콘서트").name == "고척스카이돔"
    assert find_venue("아무 데나") is None


def _write(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(
        json.dumps(
            {
                "owner_name": "김",
                "restaurant_name": "가상치킨",
                "cuisine": "치킨",
                "region": "서울 마포구 상암동",
                "goal": "g",
                "preferences": {"nearby_venues": ["상암 DMC"]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_set_location_saves_and_resets_manual_venues(tmp_path):
    path = _write(tmp_path)
    p = OwnerProfile.load(path)
    loc = p.set_location("부산 연제구 거제동")
    p.save(path)
    again = OwnerProfile.load(path)
    assert again.region == "부산 연제구 거제동"
    assert loc.nearby_venues == ("부산아시아드주경기장",)  # 상암 DMC 는 버림
    assert "부산아시아드주경기장" in again.to_prompt()


def test_env_override_moves_virtual_store(tmp_path, monkeypatch):
    monkeypatch.setenv("STORE_REGION", "서울 구로구 고척동")
    p = OwnerProfile.load(_write(tmp_path))
    assert p.region == "서울 구로구 고척동"
    assert p.location().nearby_venues == ("고척스카이돔",)
