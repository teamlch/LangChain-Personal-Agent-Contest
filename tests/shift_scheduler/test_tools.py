"""기능 3 테스트. 기능3 담당이 구현하면서 채운다."""

from restaurant_agent.features.shift_scheduler import FEATURE


def test_feature_contract():
    assert FEATURE.name == "shift_scheduler"
    assert "publish_schedule" in FEATURE.approval_required


def test_manager_constraints_are_read_only():
    """관리자 영역(평가·근태·불화)을 고치는 도구가 없어야 한다."""
    names = {t.name for t in FEATURE.tools}
    assert not any(
        n.startswith(("update_manager", "set_manager", "rate_", "evaluate_")) for n in names
    )


# TODO(기능3): 휴무 요청 반영, do_not_pair 위반 검출, 주간 근로시간 상한 위반 검출,
#              이미 반영된 요청(중복)에는 다시 개입하지 않는지
