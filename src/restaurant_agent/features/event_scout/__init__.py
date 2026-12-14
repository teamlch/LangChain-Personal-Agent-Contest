"""기능 2: Google·네이버 검색으로 매출에 영향을 줄 이벤트·변동·하이프를 찾아 공용 캘린더에 기록하고 알림."""

from restaurant_agent.core.feature import Feature
from restaurant_agent.features.event_scout.prompts import build_system_prompt
from restaurant_agent.features.event_scout.tools import APPROVAL_REQUIRED, TOOLS, pending_alerts

FEATURE = Feature(
    name="event_scout",
    description=(
        "Google·네이버 검색으로 매장 매출에 영향을 줄 외부 이벤트(스포츠 경기, 지역 축제·행사, "
        "공휴일, 도로 통제 같은 지역 변동, 매장/메뉴 관련 하이프)를 찾고, 매장과의 연관성과 예상 수요 "
        "증감을 계산해 공용 캘린더에 기록한다. 이미 기록된 일정의 연기·취소도 확인한다. 일일 스캔 이벤트에 사용."
    ),
    tools=TOOLS,
    build_system_prompt=build_system_prompt,
    approval_required=APPROVAL_REQUIRED,
    followups=pending_alerts,
)
