"""기능 2 도구 (스텁).

시그니처와 docstring 은 LLM 이 읽는 도구 설명이므로 구현하면서 함께 다듬는다.
지금은 전체 흐름이 돌아가도록 'not_implemented' 응답만 돌려준다.
"""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool


def _todo(tool_name: str, **args: Any) -> dict[str, Any]:
    return {"status": "not_implemented", "tool": tool_name, "args": args}


# ---- 읽기 도구 ----------------------------------------------------------------


@tool
def web_search(query: str, max_results: int = 5) -> dict[str, Any]:
    """일반 웹 검색. 결과마다 제목, URL, 요약, 게시일을 돌려준다."""
    # TODO(기능2): Tavily 등 검색 API 연동 (TAVILY_API_KEY)
    return _todo("web_search", query=query, max_results=max_results)


@tool
def find_sports_schedule(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD) 중 국가대표·주요 프로 스포츠 경기 일정(킥오프 시각 KST 포함)을 찾는다."""
    # TODO(기능2)
    return _todo("find_sports_schedule", start_date=start_date, end_date=end_date)


@tool
def find_local_events(region: str, start_date: str, end_date: str) -> dict[str, Any]:
    """매장 지역(region) 근처 축제·공연·행사·공휴일 정보를 찾는다."""
    # TODO(기능2)
    return _todo("find_local_events", region=region, start_date=start_date, end_date=end_date)


@tool
def check_sns_buzz(keywords: list[str]) -> dict[str, Any]:
    """매장명·대표 메뉴 등 keywords 가 SNS 에서 갑자기 화제가 되고 있는지 확인한다."""
    # TODO(기능2)
    return _todo("check_sns_buzz", keywords=keywords)


@tool
def list_notified_events(days: int = 14) -> dict[str, Any]:
    """최근 days 일 동안 사장님께 이미 알린 이벤트 목록 (중복 알림 방지용)."""
    # TODO(기능2): 알림 이력 저장소 (파일/SQLite 등)
    return _todo("list_notified_events", days=days)


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


@tool
def send_owner_alert(title: str, body: str, event_date: str) -> dict[str, Any]:
    """사장님 휴대폰 등으로 이벤트 알림을 보낸다. 실행 전 승인이 필요하다."""
    # TODO(기능2): 카카오톡/슬랙/문자 등 채널 연동, 알림 이력 저장
    return _todo("send_owner_alert", title=title, body=body, event_date=event_date)


TOOLS = [
    web_search,
    find_sports_schedule,
    find_local_events,
    check_sns_buzz,
    list_notified_events,
    send_owner_alert,
]

APPROVAL_REQUIRED = ("send_owner_alert",)
