"""기능 1 전체 흐름 (API 키 없이): 발주 이벤트 → 서브에이전트 → 실수 확인 → 수정 요청 승인/거절.

가짜 모델이 정해진 도구 호출을 내보내고, 도구는 실제 코드로 실행된다.
deepagents/langgraph 를 올렸을 때 서브에이전트 안의 승인(interrupt)이 깨지지 않는지 지킨다.
"""

from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage

from restaurant_agent.cli import run_event
from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.events import load_events
from restaurant_agent.core.profile import OwnerProfile

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"


class ScriptedModel(GenericFakeChatModel):
    """스크립트대로 답하고, 받은 도구 결과(ToolMessage)를 기록한다."""

    seen: list = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        self.seen.extend(m for m in messages if isinstance(m, ToolMessage))
        return super()._generate(messages, *args, **kwargs)


def _call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.mark.parametrize(("answer", "outcome"), [("y", "acted"), ("n", "rejected")])
def test_order_correction_flow(tmp_path, monkeypatch, answer, outcome):
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path))
    profile = OwnerProfile.load(EXAMPLES / "owner_profile_chicken.json")
    event = load_events(EXAMPLES / "sales_ordering" / "events.jsonl")[1]  # 닭 400마리
    p = event.payload
    proposed = [
        {"item": "닭(10호)", "qty": 67, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    script = iter(
        [
            _call("task", {"description": "발주 확인", "subagent_type": "sales_ordering"}, "c1"),
            _call(
                "check_order_mistakes",
                {
                    "order_id": p["order_id"],
                    "supplier": p["supplier"],
                    "items": p["items"],
                    "safety_stock_pct": 5,
                    "max_waste_pct": 5,
                },
                "c2",
            ),
            _call(
                "request_order_correction",
                {
                    "order_id": p["order_id"],
                    "supplier": p["supplier"],
                    "original_items": p["items"],
                    "proposed_items": proposed,
                    "reasons": ["닭 400마리: 폐기 예상"],
                    "delivery_date": "2026-12-16",
                },
                "c3",
            ),
            AIMessage(content="서브에이전트 완료"),
            AIMessage(content="최종 보고"),
        ]
    )
    model = ScriptedModel(messages=script)
    model.seen = []
    record = run_event(build_agent(profile, model=model), event, auto_approve=answer)

    assert record.outcome == outcome
    assert [a["action"]["name"] for a in record.approvals] == ["request_order_correction"]

    results = {m.name: m for m in model.seen}
    assert '"확인 필요"' in results["check_order_mistakes"].content  # 실제 도구가 400마리를 잡음
    drafts = list(tmp_path.glob("*.md"))
    if answer == "y":
        assert '"corrected"' in results["request_order_correction"].content
        assert len(drafts) == 1 and "수정 발주서" in drafts[0].read_text(encoding="utf-8")
        # 승인 후 결과물: 거래처에 복사해 보낼 수정 발주 문장 + 발주서 원문
        [made] = record.deliverables
        assert made["kind"] == "order" and made["to"] == p["supplier"]
        assert "고쳐 주세요" in made["text"] and "수정 발주서" in made["detail"]
        assert all("result" not in c for c in record.tool_calls)  # 원문은 기록에 두 번 남기지 않음
    else:
        assert record.deliverables == []
        assert results["request_order_correction"].status == "error"  # 거절 → 실행 안 됨
        assert drafts == []
