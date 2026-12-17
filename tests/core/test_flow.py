"""전체 흐름 테스트: 이벤트 → 메인 에이전트 → 서브에이전트 → 승인(interrupt) → 기록.

LLM 대신 정해진 순서로 답하는 가짜 모델을 쓰므로 API 키 없이 돈다.
"""

from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from restaurant_agent.cli import run_event
from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.events import load_events
from restaurant_agent.core.profile import OwnerProfile

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"


class ScriptedModel(GenericFakeChatModel):
    """bind_tools 를 지원하는 가짜 모델 (도구 바인딩은 무시하고 스크립트대로 답함)."""

    def bind_tools(self, tools, **kwargs):
        return self


def _call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.fixture
def profile():
    return OwnerProfile.load(EXAMPLES / "owner_profile.json")


@pytest.fixture
def order_event():
    return load_events(EXAMPLES / "sales_ordering" / "events.jsonl")[1]


def _order_script():
    return iter(
        [
            # 메인 에이전트 → 기능1 서브에이전트에 위임
            _call(
                "task",
                {"description": "발주 확인", "subagent_type": "sales_ordering"},
                "c1",
            ),
            # 서브에이전트 → 발주 제출 시도 (승인 필요)
            _call(
                "submit_order_draft",
                {"supplier": "한빛축산", "items": [{"item": "닭", "qty": 70}]},
                "c2",
            ),
            AIMessage(content="서브에이전트 완료"),
            AIMessage(content="발주표: 닭 70마리"),
        ]
    )


@pytest.mark.parametrize(("answer", "expected"), [("y", "acted"), ("n", "rejected")])
def test_approval_flow(profile, order_event, answer, expected, tmp_path):
    agent = build_agent(profile, model=ScriptedModel(messages=_order_script()))
    record = run_event(agent, order_event, auto_approve=answer)

    assert record.outcome == expected
    assert [a["action"]["name"] for a in record.approvals] == ["submit_order_draft"]
    assert any(c["name"] == "task" for c in record.tool_calls)


@pytest.mark.parametrize(("answer", "status"), [("y", "ok"), ("n", "rejected")])
def test_trace_includes_subagent_tool_calls(profile, order_event, answer, status):
    """하위 에이전트의 도구 호출도 실행 기록에 남고, 승인 대기 후 재개해도 중복되지 않는다."""
    agent = build_agent(profile, model=ScriptedModel(messages=_order_script()))
    record = run_event(agent, order_event, auto_approve=answer)

    calls = [(c["name"], c["agent"], c["status"]) for c in record.tool_calls]
    assert calls == [
        ("task", "main", "ok"),
        ("submit_order_draft", "sales_ordering", status),
    ]
    assert record.tool_calls[0]["output"] == "서브에이전트 완료"
    assert record.tool_calls[1]["args"]["supplier"] == "한빛축산"


def test_no_action(profile, order_event):
    model = ScriptedModel(messages=iter([AIMessage(content="[NO_ACTION] 이미 확인한 발주")]))
    record = run_event(build_agent(profile, model=model), order_event, auto_approve="y")

    assert record.outcome == "no_action"
    assert record.approvals == []


def test_final_answer_from_content_blocks(profile, order_event):
    """추론 모델처럼 content 가 블록 목록이어도 본문 텍스트만 기록한다."""
    blocks = [
        {"type": "reasoning", "id": "r1", "summary": []},
        {"type": "text", "text": "[NO_ACTION] 중복"},
    ]
    model = ScriptedModel(messages=iter([AIMessage(content=blocks)]))
    record = run_event(build_agent(profile, model=model), order_event, auto_approve="y")
    assert record.final_answer == "[NO_ACTION] 중복"
    assert record.outcome == "no_action"


def test_followup_asks_approval_after_agent_finishes(profile, order_event):
    """모델이 알림 도구를 안 불러도, 기능의 followups 가 있으면 끝난 뒤 승인 요청이 뜬다."""
    from restaurant_agent.core.feature import Feature, Followup
    from restaurant_agent.core.runner import APPROVE, EventRun, reject

    sent = []

    def followups(since):
        return (
            []
            if sent
            else [Followup("send_owner_alert", {"title": "t"}, "알림", lambda: sent.append(1))]
        )

    feature = Feature("fake", "가짜", [], lambda p: "", followups=followups)
    model = ScriptedModel(messages=iter([AIMessage(content="일정 2건 기록")]))
    for decision, expected_sent, outcome in [(reject(), [], "rejected"), (APPROVE, [1], "acted")]:
        run = EventRun(
            build_agent(profile, model=model, features=[]), order_event, features=[feature]
        )
        model.messages = iter([AIMessage(content="일정 2건 기록")])
        pending = run.start()
        assert [p["name"] for p in pending] == ["send_owner_alert"]
        assert run.resume([decision]) is None
        assert sent == expected_sent
        assert run.record().outcome == outcome
        assert run.record().occurred_at == order_event.occurred_at.isoformat()  # 일어난 시각
        last = run.record().tool_calls[-1]
        assert (last["name"], last["agent"]) == ("send_owner_alert", "followup")
        assert last["status"] == ("ok" if expected_sent else "rejected")


def test_followup_skipped_when_owner_already_rejected_same_tool(profile, order_event):
    """실행 중 사장님이 거절한 도구는 끝난 뒤 후속 조치로 다시 묻지 않는다. 다른 도구는 그대로 묻는다."""
    from restaurant_agent.core.feature import Feature, Followup
    from restaurant_agent.core.runner import EventRun, reject

    def followups(since):
        return [
            Followup("publish_schedule", {"draft_id": "D-1"}, "공지", lambda: None),
            Followup("send_owner_alert", {"title": "t"}, "알림", lambda: None),
        ]

    feature = Feature("fake", "가짜", [], lambda p: "", followups=followups)
    model = ScriptedModel(messages=iter([AIMessage(content="끝")]))
    run = EventRun(build_agent(profile, model=model, features=[]), order_event, features=[feature])
    run.approvals = [
        {"action": {"name": "publish_schedule", "args": {"draft_id": "D-1"}}, "decision": reject()}
    ]
    pending = run._check_followups()
    assert [p["name"] for p in pending] == ["send_owner_alert"]


def test_followup_fallback_asked_after_reject(profile, order_event):
    """거절한 후속 조치에 대안(fallback)이 있으면 이어서 묻는다. 대안까지 거절하면 끝."""
    from restaurant_agent.core.feature import Feature, Followup
    from restaurant_agent.core.runner import APPROVE, EventRun, reject

    done = []

    def followups(since):
        cut = Followup("apply_cut", {}, "줄인 발주", lambda: done.append("cut"))
        return [Followup("call", {}, "호출", lambda: done.append("call"), fallback=lambda: [cut])]

    feature = Feature("fake", "가짜", [], lambda p: "", followups=followups)
    for second, expected in [(APPROVE, ["cut"]), (reject(), [])]:
        done.clear()
        model = ScriptedModel(messages=iter([AIMessage(content="끝")]))
        run = EventRun(
            build_agent(profile, model=model, features=[]), order_event, features=[feature]
        )
        assert [p["name"] for p in run.start()] == ["call"]
        assert [p["name"] for p in run.resume([reject()])] == ["apply_cut"]
        assert run.resume([second]) is None and run.done
        assert done == expected


def test_trace_names_subagent_without_parent_chain():
    """실제 모델이 도구를 한꺼번에 부르면 부모 체인 콜백이 없어도, 에이전트 이름으로 하위 에이전트를 남긴다."""
    from uuid import uuid4

    from restaurant_agent.core.trace import MAIN_AGENT_NAME, ToolTrace

    trace = ToolTrace()
    trace.on_tool_start(
        {"name": "task"},
        "",
        run_id=uuid4(),
        parent_run_id=uuid4(),
        inputs={"subagent_type": "shift_scheduler"},
        metadata={"lc_agent_name": MAIN_AGENT_NAME},
    )
    trace.on_tool_start(
        {"name": "load_staff_roster"},
        "",
        run_id=uuid4(),
        parent_run_id=uuid4(),
        inputs={},
        metadata={"lc_agent_name": "shift_scheduler"},
    )
    trace.on_tool_start(
        {"name": "web_search"}, "", run_id=uuid4(), parent_run_id=uuid4(), inputs={}
    )
    assert [(c["agent"], c["name"]) for c in trace.calls] == [
        ("main", "task"),
        ("shift_scheduler", "load_staff_roster"),
        ("main", "web_search"),
    ]
