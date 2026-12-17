"""기능 3: 직원 요청(휴무·시간 변경·교대)을 받아 근무표 초안을 자동 작성."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.shift_scheduler.prompts import build_system_prompt
from restaurant_agent.features.shift_scheduler.tools import (
    APPROVAL_REQUIRED,
    TOOLS,
    pending_publish,
)

FEATURE = Feature(
    name="shift_scheduler",
    description=(
        "직원의 휴무·근무 가능 시간·교대 요청을 반영해 주간 근무표 초안을 만들고, "
        "인원 공백·노동법 위반·관리자가 지정한 제약(함께 배치 금지 등)을 검사한다. "
        "공지된 근무표에서 직원이 갑자기 못 나오면(긴급 휴무) 그 칸만 대타를 찾고, 빈 칸이 남으면 "
        "그날 매출·발주 영향까지 함께 보고한다. 긴급 휴무가 취소되면 원래대로 되돌린다. "
        "직원 요청 접수, 근무표 작성 시점, 긴급 휴무·긴급 휴무 취소 이벤트에 사용."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
    followups=pending_publish,
)
