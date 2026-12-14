"""기능 2: 웹 검색으로 매출에 영향을 줄 이벤트(국가대표 경기, 지역 행사, SNS 화제 등)를 찾아 알림."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.event_scout.prompts import build_system_prompt
from restaurant_agent.features.event_scout.tools import APPROVAL_REQUIRED, TOOLS

FEATURE = Feature(
    name="event_scout",
    description=(
        "웹 검색으로 매장 매출에 영향을 줄 외부 이벤트(스포츠 경기, 지역 축제·행사, 날씨, "
        "매장/메뉴 관련 SNS 화제)를 찾아 예상 영향과 준비 사항을 정리한다. 일일 스캔 이벤트에 사용."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
)
