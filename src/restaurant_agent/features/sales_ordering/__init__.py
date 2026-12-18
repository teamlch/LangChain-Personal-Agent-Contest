"""기능 1: 매출·발주 분석 → 발주 추천 → 발주 실수 확인."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.sales_ordering.notify import NOTIFIERS
from restaurant_agent.features.sales_ordering.prompts import build_system_prompt
from restaurant_agent.features.sales_ordering.tools import APPROVAL_REQUIRED, TOOLS

FEATURE = Feature(
    name="sales_ordering",
    description=(
        "매출·발주 이력을 분석해 다음 발주량을 추천하고, 방금 넣은 발주에 실수(너무 적거나 많은 "
        "수량, 누락, 중복)가 없는지 확인한 뒤, 문제가 있으면 사장님께 수정안 확인을 요청한다. "
        "매출 마감, 발주 입력, 재고 관련 이벤트에 사용. "
        "동네 일정 수요 변화 이벤트(sales_ordering.demand_change, 취소 포함)도 반드시 이 기능에 맡길 것: "
        "'이미 반영돼 있다'는 것은 이 이벤트를 이 기능이 처리한 뒤의 이야기이고, 맡기지 않으면 그날 수요 "
        "변화가 발주에 전혀 반영되지 않는다. "
        "맡길 때 '분석만 하라'거나 '승인 요청·수정 요청을 하지 말라'고 막지 말 것: 이 기능의 "
        "발주서 확정·수정 요청 도구는 실행 직전에 시스템이 사장님 승인을 자동으로 받으므로, "
        "사장님 허락 없이 외부에 나가는 일은 생기지 않는다. "
        "맡길 때 이벤트 원문(at= 시각과 payload)을 그대로 함께 넘길 것: 거래처 주문 마감을 따질 때 쓴다."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
    notifiers=NOTIFIERS,
)
