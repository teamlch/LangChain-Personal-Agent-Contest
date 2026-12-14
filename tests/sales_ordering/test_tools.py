"""기능 1 테스트. 기능1 담당이 구현하면서 채운다."""

from restaurant_agent.features.sales_ordering import FEATURE


def test_feature_contract():
    assert FEATURE.name == "sales_ordering"
    assert "submit_order_draft" in FEATURE.approval_required


# TODO(기능1): recommend_order / check_order_mistakes 결과 검증
#   - 단위 착오(예: 평소 70마리 → 400마리) 를 실수로 잡는지
#   - 같은 order_id 중복 이벤트에는 다시 개입하지 않는지
