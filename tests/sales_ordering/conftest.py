"""기능 1 테스트의 예제 데이터(data/examples/sales_ordering/)는 치킨집 기준이다.

공용 기본 프로필은 282브런치지만, 여기 테스트는 데이터와 맞는 치킨집 프로필로 고정한다.
"""

import pytest


@pytest.fixture(autouse=True)
def _chicken_profile(monkeypatch):
    monkeypatch.setenv("OWNER_PROFILE_PATH", "data/examples/owner_profile_chicken.json")


@pytest.fixture(autouse=True)
def _chicken_data(monkeypatch):
    """.env 에 282 발주 데이터 경로가 있어도 여기 테스트는 치킨집 예제 데이터로."""
    monkeypatch.delenv("SALES_ORDERING_DATA_DIR", raising=False)
