"""연결 장면 전체 흐름: 긴급 휴무 이벤트 → 기능 3 대타 찾기 → 매장 트윈 → 호출/발주 승인.

가짜 모델이 정해진 순서로 도구를 부르고, 도구는 실제로 실행된다 (API 키 불필요).
"""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from restaurant_agent.cli import run_event
from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.events import load_events
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.shift_scheduler import FEATURE as SHIFT
from restaurant_agent.features.store_twin import FEATURE as TWIN

from .conftest import BRUNCH, ROOT

EVENTS = BRUNCH / "agent" / "store_twin" / "events.jsonl"


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def _event(eid="st282-001"):
    return next(e for e in load_events(EVENTS) if e.id == eid)


def _urgent_args(event):
    return {
        "staff_id": event.payload["staff_id"],
        "date": event.payload["date"],
        "reason": event.payload["reason"],
        "reported_at": event.occurred_at.isoformat(),
    }


def _agent(script, profile="owner_profile.json"):
    path = ROOT / "data" / "examples" / profile
    model = ScriptedModel(messages=iter(script))
    return build_agent(OwnerProfile.load(path), model=model, features=[SHIFT, TWIN])


@pytest.mark.parametrize(("answer", "expected"), [("y", "acted"), ("n", "rejected")])
def test_model_forgets_twin_followup_still_asks_call(answer, expected, brunch_env):
    """모델이 기능 3만 부르고 끝나도, 코드가 '호출할까요?' 승인을 꼭 묻는다 (발주는 그대로)."""
    event = _event()
    script = [
        _call("task", {"description": "긴급 휴무", "subagent_type": "shift_scheduler"}, "c1"),
        _call("handle_urgent_absence", _urgent_args(event), "c2"),
        AIMessage(content="대타 없음: 12/19 주방 2칸 공백, 호출 72,000원"),
        AIMessage(content="[근무 공백] 12/19 토 · 주방 2칸 · 호출 72,000원"),
    ]
    record = run_event(_agent(script), event, auto_approve=answer)
    # 호출을 거절하면 놓칠 매출은 그대로 → 줄인 발주서를 이어서 묻는다 (core 후속 조치 대안)
    asked = ["request_on_call_staff"] + (["apply_absence_order_cut"] if answer == "n" else [])
    assert [a["action"]["name"] for a in record.approvals] == asked
    assert "호출 권장" in record.approvals[0]["action"]["description"]
    assert record.outcome == expected
    outbox = brunch_env / "shift_state" / "outbox" / "call-E01-2026-12-19.txt"
    assert outbox.exists() == (answer == "y")
    calls = [d for d in record.deliverables if d["kind"] == "call"]
    assert len(calls) == (answer == "y")
    if calls:
        assert calls[0]["title"] == "일용직 호출 요청" and "구합니다" in calls[0]["text"]
    last = record.tool_calls[-1]
    assert (last["name"], last["agent"]) == (asked[-1], "followup")


def test_model_uses_twin_no_duplicate_followup(brunch_env):
    """모델이 트윈까지 부르고 호출 승인을 받으면, 후속 조치가 같은 걸 다시 묻지 않는다."""
    event = _event()
    script = [
        _call("task", {"description": "긴급 휴무", "subagent_type": "shift_scheduler"}, "c1"),
        _call("handle_urgent_absence", _urgent_args(event), "c2"),
        AIMessage(content="대타 없음"),
        _call("task", {"description": "매출·발주 영향", "subagent_type": "store_twin"}, "c3"),
        _call(
            "assess_absence_impact",
            {"staff_id": "E01", "date": "2026-12-19", "reported_at": event.occurred_at.isoformat()},
            "c4",
        ),
        _call("request_on_call_staff", {"staff_id": "E01", "date": "2026-12-19"}, "c5"),
        AIMessage(content="호출 요청 승인됨, 발주 그대로"),
        AIMessage(content="[대타 호출] 12/19 토 · 주방 2칸 · 72,000원 · 발주 그대로"),
    ]
    record = run_event(_agent(script), event, auto_approve="y")
    assert record.outcome == "acted"
    assert [a["action"]["name"] for a in record.approvals] == ["request_on_call_staff"]
    names = [c["name"] for c in record.tool_calls]
    assert "assess_absence_impact" in names


def test_no_call_profile_asks_order_cut(brunch_env, monkeypatch):
    """개인화: 일용직을 안 부르는 사장님 → 같은 결근에 '줄인 발주서 만들까요?'를 묻고, 승인하면 발주서가 생긴다."""
    profile = BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json"
    monkeypatch.setenv("OWNER_PROFILE_PATH", str(profile))
    event = _event()
    script = [
        _call("task", {"description": "긴급 휴무", "subagent_type": "shift_scheduler"}, "c1"),
        _call("handle_urgent_absence", _urgent_args(event), "c2"),
        AIMessage(content="대타 없음"),
        AIMessage(content="[근무 공백] 12/19 토 · 주방 2칸"),
    ]
    model = ScriptedModel(messages=iter(script))
    agent = build_agent(OwnerProfile.load(profile), model=model, features=[SHIFT, TWIN])
    record = run_event(agent, event, auto_approve="y")
    assert [a["action"]["name"] for a in record.approvals] == ["apply_absence_order_cut"]
    assert record.outcome == "acted"
    assert list((brunch_env / "order_drafts").glob("*"))
    # 승인한 줄인 발주서가 거래처 문자 결과물로 남고, 최종 보고에도 반영된다
    orders = [d for d in record.deliverables if d["tool"] == "apply_absence_order_cut"]
    assert orders and all(d["kind"] == "order" and "발주" in d["text"] for d in orders)
    assert "승인 후 발주 줄임" in record.final_answer


def test_cancel_event_asks_to_revert_cut(brunch_env, monkeypatch):
    """결근 → 줄인 발주 승인 → 결근 취소 이벤트 → '줄였던 발주 되돌릴까요?' 승인 (모델은 취소만 처리)."""
    from restaurant_agent.core.events import Event

    profile = BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json"
    monkeypatch.setenv("OWNER_PROFILE_PATH", str(profile))
    event = _event()
    first = [
        _call("task", {"description": "긴급 휴무", "subagent_type": "shift_scheduler"}, "c1"),
        _call("handle_urgent_absence", _urgent_args(event), "c2"),
        AIMessage(content="대타 없음"),
        AIMessage(content="[근무 공백] 12/19 토 · 주방 2칸"),
    ]
    agent = build_agent(
        OwnerProfile.load(profile),
        model=ScriptedModel(messages=iter(first)),
        features=[SHIFT, TWIN],
    )
    assert run_event(agent, event, auto_approve="y").outcome == "acted"

    cancel = next(e for e in load_events(EVENTS) if e.type == "shift_scheduler.absence_cancelled")
    args = {"staff_id": "E01", "date": "2026-12-19", "reported_at": cancel.occurred_at.isoformat()}
    second = [
        _call("task", {"description": "결근 취소", "subagent_type": "shift_scheduler"}, "d1"),
        _call("cancel_urgent_absence", args, "d2"),
        AIMessage(content="원래 근무표대로"),
        AIMessage(content="[결근 취소] 12/19 강민준 복귀 · 근무표 원래대로"),
    ]
    agent = build_agent(
        OwnerProfile.load(profile),
        model=ScriptedModel(messages=iter(second)),
        features=[SHIFT, TWIN],
    )
    record = run_event(agent, Event.model_validate(cancel.model_dump()), auto_approve="y")
    assert [a["action"]["name"] for a in record.approvals] == ["revert_absence_order_cut"]
    assert list((brunch_env / "order_drafts").glob("*결근취소*"))
