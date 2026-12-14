"""기능 1 도구 (스텁).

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
def load_sales_history(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD) 동안의 일별·메뉴별 매출 내역을 조회한다."""
    # TODO(기능1): data/examples/sales_ordering/sales.csv 또는 POS 연동에서 읽기
    return _todo("load_sales_history", start_date=start_date, end_date=end_date)


@tool
def load_order_history(start_date: str, end_date: str) -> dict[str, Any]:
    """기간(YYYY-MM-DD) 동안의 품목별 발주 내역(거래처, 수량, 단가)을 조회한다."""
    # TODO(기능1): data/examples/sales_ordering/orders.csv 에서 읽기
    return _todo("load_order_history", start_date=start_date, end_date=end_date)


@tool
def analyze_consumption(item: str | None = None, days: int = 28) -> dict[str, Any]:
    """최근 days 일 동안 품목별 소진량·요일 패턴·추세를 분석한다. item 을 주면 그 품목만."""
    # TODO(기능1): 매출 → 메뉴 레시피(BOM) → 식자재 소진량 환산
    return _todo("analyze_consumption", item=item, days=days)


@tool
def recommend_order(target_date: str, demand_adjustment_pct: float = 0.0) -> dict[str, Any]:
    """target_date 납품분 발주 추천을 만든다.

    demand_adjustment_pct: 이벤트 등으로 예상되는 수요 증감(%). 기능 2(event_scout) 결과를 반영할 때 사용.
    """
    # TODO(기능1)
    return _todo(
        "recommend_order", target_date=target_date, demand_adjustment_pct=demand_adjustment_pct
    )


@tool
def check_order_mistakes(order_id: str) -> dict[str, Any]:
    """입력된 발주(order_id)를 추천치·과거 패턴과 비교해 실수 의심 항목을 찾는다.

    예: 단위 착오(10 vs 100), 평소 품목 누락, 같은 품목 중복 발주, 단가 급변.
    """
    # TODO(기능1)
    return _todo("check_order_mistakes", order_id=order_id)


# ---- 외부 영향 도구 (승인 필요) ---------------------------------------------------


@tool
def submit_order_draft(
    supplier: str, items: list[dict[str, Any]], memo: str = ""
) -> dict[str, Any]:
    """거래처에 보낼 발주서를 확정/전송한다. 실행 전 사장님 승인이 필요하다.

    items: [{"item": "닭(10호)", "qty": 40, "unit": "마리"}, ...]
    """
    # TODO(기능1): 실제 전송 대신 발주서 파일 생성 등으로 시작해도 됨
    return _todo("submit_order_draft", supplier=supplier, items=items, memo=memo)


TOOLS = [
    load_sales_history,
    load_order_history,
    analyze_consumption,
    recommend_order,
    check_order_mistakes,
    submit_order_draft,
]

APPROVAL_REQUIRED = ("submit_order_draft",)
