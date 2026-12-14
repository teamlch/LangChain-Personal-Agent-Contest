"""기능 1: 매출·발주 분석 → 발주 추천 → 발주 실수 확인."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.sales_ordering.prompts import build_system_prompt
from restaurant_agent.features.sales_ordering.tools import APPROVAL_REQUIRED, TOOLS

FEATURE = Feature(
    name="sales_ordering",
    description=(
        "매출·발주 이력을 분석해 다음 발주량을 추천하고, 방금 넣은 발주에 실수(수량 이상, 누락, "
        "중복)가 없는지 확인한다. 매출 마감, 발주 입력, 재고 관련 이벤트에 사용."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
)
