"""기능 3 도구 (스텁).

시그니처와 docstring 은 LLM 이 읽는 도구 설명이므로 구현하면서 함께 다듬는다.
지금은 전체 흐름이 돌아가도록 'not_implemented' 응답만 돌려준다.

관리자 영역(직원 평가, 근태 평가, 직원 간 불화)은 에이전트가 만들거나 고치지 않는다.
사장님이 data 파일/화면으로 입력한 것을 load_manager_constraints 로 읽기만 한다.
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool


def _todo(tool_name: str, **args: Any) -> dict[str, Any]:
    return {"status": "not_implemented", "tool": tool_name, "args": args}


# ---- 읽기 도구 ----------------------------------------------------------------


@tool
def load_staff_roster() -> dict[str, Any]:
    """직원 명단: 역할(주방/홀), 숙련도, 고용 형태, 주간 최대 근무시간, 평소 근무 가능 시간."""
    # TODO(기능3): data/examples/shift_scheduler/staff.csv 에서 읽기
    return _todo("load_staff_roster")


@tool
def load_staff_requests(week_start: str, status: str = "pending") -> dict[str, Any]:
    """week_start(YYYY-MM-DD, 월요일) 주의 직원 요청(휴무, 시간 변경, 교대)을 조회한다.

    status: pending(미처리) / applied(반영됨) / all
    """
    # TODO(기능3): data/examples/shift_scheduler/requests.jsonl 에서 읽기
    return _todo("load_staff_requests", week_start=week_start, status=status)


@tool
def load_manager_constraints() -> dict[str, Any]:
    """사장님이 직접 입력한 배치 제약을 읽는다 (읽기 전용).

    예: 함께 배치하지 않을 직원 쌍, 마감조에 꼭 필요한 숙련자, 특정 직원 근무시간 상한.
    평가·근태·불화의 '이유'는 담지 않고 배치 규칙만 담는다.
    """
    # TODO(기능3): data/examples/shift_scheduler/manager_constraints.json 에서 읽기
    return _todo("load_manager_constraints")


@tool
def load_current_schedule(week_start: str) -> dict[str, Any]:
    """week_start 주에 이미 확정/공지된 근무표를 조회한다 (변경분만 다시 짜기 위해)."""
    # TODO(기능3)
    return _todo("load_current_schedule", week_start=week_start)


@tool
def estimate_staffing_needs(week_start: str, demand_adjustment_pct: float = 0.0) -> dict[str, Any]:
    """요일·시간대별 필요 인원(주방/홀)을 추정한다.

    demand_adjustment_pct: 이벤트 등으로 예상되는 수요 증감(%). 기능 2(event_scout)·기능 1 결과를 반영.
    """
    # TODO(기능3): 기본 필요 인원표 + 매출 패턴/이벤트 보정
    return _todo(
        "estimate_staffing_needs",
        week_start=week_start,
        demand_adjustment_pct=demand_adjustment_pct,
    )


# ---- 작성·검사 도구 -------------------------------------------------------------


@tool
def generate_shift_draft(week_start: str, keep_existing: bool = True) -> dict[str, Any]:
    """명단·요청·관리자 제약·필요 인원을 반영해 주간 근무표 초안을 만든다.

    keep_existing: True 면 이미 공지된 근무표에서 바뀌어야 하는 칸만 다시 배정 (직원 혼란 최소화).
    """
    # TODO(기능3): 규칙 기반 배정 또는 OR-Tools 같은 솔버 사용
    return _todo("generate_shift_draft", week_start=week_start, keep_existing=keep_existing)


@tool
def validate_schedule(draft_id: str) -> dict[str, Any]:
    """근무표 초안을 검사한다: 인원 공백, 주간 근로시간 상한, 휴게시간, 연속 근무,
    관리자 제약 위반, 반영 못 한 직원 요청."""
    # TODO(기능3)
    return _todo("validate_schedule", draft_id=draft_id)


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


@tool
def publish_schedule(draft_id: str, message_to_staff: str = "") -> dict[str, Any]:
    """근무표를 확정하고 직원들에게 공지한다. 실행 전 사장님 승인이 필요하다."""
    # TODO(기능3): 단톡방/문자 등 채널 연동, 요청 상태를 applied 로 갱신
    return _todo("publish_schedule", draft_id=draft_id, message_to_staff=message_to_staff)


TOOLS = [
    load_staff_roster,
    load_staff_requests,
    load_manager_constraints,
    load_current_schedule,
    estimate_staffing_needs,
    generate_shift_draft,
    validate_schedule,
    publish_schedule,
]

APPROVAL_REQUIRED = ("publish_schedule",)
