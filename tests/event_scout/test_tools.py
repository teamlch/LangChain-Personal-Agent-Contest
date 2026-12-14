"""기능 2 테스트. 기능2 담당이 구현하면서 채운다."""

from restaurant_agent.features.event_scout import FEATURE


def test_feature_contract():
    assert FEATURE.name == "event_scout"
    assert "send_owner_alert" in FEATURE.approval_required


# TODO(기능2): 검색 결과 파싱, 이미 알린 이벤트 재알림 방지, 무관한 지역/업종 이벤트 제외
