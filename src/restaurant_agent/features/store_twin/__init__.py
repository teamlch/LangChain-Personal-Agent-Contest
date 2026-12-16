"""매장 트윈: 근무표(기능 3)와 발주(기능 1)를 잇는다 — 일손이 빈 날 놓칠 매출 → 호출 vs 발주 줄이기."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.store_twin.prompts import build_system_prompt
from restaurant_agent.features.store_twin.tools import (
    APPROVAL_REQUIRED,
    TOOLS,
    pending_absence_followups,
)

FEATURE = Feature(
    name="store_twin",
    description=(
        "매장 트윈: 근무표와 발주를 잇는다. 긴급 휴무로 대타를 다 못 구한 날, 30분 단위로 손님과 일손을 "
        "비교해 놓칠 매출을 계산하고, 일용직 호출이 나은지 발주를 줄이는 게 나은지 판단해 승인을 요청한다. "
        "shift_scheduler 가 긴급 휴무(urgent_absence)를 처리한 다음에 이어서 사용. "
        "맡길 때 이벤트 원문(at= 시각과 payload의 staff_id·date)을 그대로 넘길 것."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
    followups=pending_absence_followups,
)
