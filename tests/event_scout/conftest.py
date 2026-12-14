"""기능 2 단위 테스트는 상암 치킨집(저녁 장사, 월드컵경기장 근처) 시나리오로 짜여 있다.

공용 기본 프로필은 282브런치지만, 여기 테스트는 비교용 치킨집 프로필로 고정한다.
브런치 기준 판단은 test_brunch_profile.py 가 따로 확인한다.
"""

import pytest


@pytest.fixture(autouse=True)
def _chicken_profile(monkeypatch):
    monkeypatch.setenv("OWNER_PROFILE_PATH", "data/examples/owner_profile_chicken.json")
