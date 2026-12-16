"""기능 3 전체 흐름: 주간 근무표 이벤트 → 서브에이전트 → 초안·검사 → 공지 승인(interrupt).

가짜 모델이 정해진 순서로 도구를 부르고, 도구는 실제로 실행된다 (API 키 불필요).
"""

from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from restaurant_agent.cli import run_event
from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.events import load_events
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.shift_scheduler import FEATURE

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


def _script(week_start, as_of):
    draft_id = f"D-{week_start}-01"
    return iter(
        [
            _call(
                "task", {"description": "다음 주 근무표", "subagent_type": "shift_scheduler"}, "c1"
            ),
            _call("estimate_staffing_needs", {"week_start": week_start}, "c2"),
            _call("generate_shift_draft", {"week_start": week_start, "as_of": as_of}, "c3"),
            _call("validate_schedule", {"draft_id": draft_id}, "c4"),
            _call(
                "publish_schedule", {"draft_id": draft_id, "message_to_staff": "연말 근무표"}, "c5"
            ),
            AIMessage(content="근무표 초안 완료"),
            AIMessage(content="연말 주 근무표: 12/31 홀 1명 부족"),
        ]
    )


@pytest.mark.parametrize(("answer", "expected"), [("y", "acted"), ("n", "rejected")])
def test_weekly_schedule_flow(answer, expected, state_dir):
    profile = OwnerProfile.load(EXAMPLES / "owner_profile.json")
    event = next(
        e
        for e in load_events(EXAMPLES / "shift_scheduler" / "events.jsonl")
        if e.type == "shift_scheduler.weekly_schedule_due"
    )
    week = event.payload["week_start"]
    model = ScriptedModel(messages=_script(week, event.occurred_at.isoformat()))
    agent = build_agent(profile, model=model, features=[FEATURE])
    record = run_event(agent, event, auto_approve=answer)

    assert record.outcome == expected
    assert [a["action"]["name"] for a in record.approvals] == ["publish_schedule"]
    published = state_dir / "published" / f"{week}.json"
    assert published.exists() == (answer == "y")
    # 승인하면 직원 단톡방에 붙일 공지문이 결과물로 남는다
    kinds = [d["kind"] for d in record.deliverables]
    assert kinds == (["notice"] if answer == "y" else [])


def _script_without_publish(week_start, as_of):
    """이슈 #9: 모델이 초안·검사까지만 하고 공지 승인 요청(publish_schedule) 없이 끝나는 경우."""
    draft_id = f"D-{week_start}-01"
    return iter(
        [
            _call(
                "task", {"description": "다음 주 근무표", "subagent_type": "shift_scheduler"}, "c1"
            ),
            _call("estimate_staffing_needs", {"week_start": week_start}, "c2"),
            _call("generate_shift_draft", {"week_start": week_start, "as_of": as_of}, "c3"),
            _call("validate_schedule", {"draft_id": draft_id}, "c4"),
            AIMessage(content="[근무표 초안] 공백 있음, 미공지"),
            AIMessage(content="[근무표 초안] 12/28 주 · 홀 공백 · 호출 제안"),
        ]
    )


@pytest.mark.parametrize(("answer", "expected"), [("y", "acted"), ("n", "rejected")])
def test_followup_asks_publish_when_model_stops_at_draft(answer, expected, state_dir):
    profile = OwnerProfile.load(EXAMPLES / "owner_profile.json")
    event = next(
        e
        for e in load_events(EXAMPLES / "shift_scheduler" / "events.jsonl")
        if e.type == "shift_scheduler.weekly_schedule_due"
    )
    week = event.payload["week_start"]
    model = ScriptedModel(messages=_script_without_publish(week, event.occurred_at.isoformat()))
    agent = build_agent(profile, model=model, features=[FEATURE])
    record = run_event(agent, event, auto_approve=answer)

    # 모델이 깜빡해도 코드가 공지 승인을 요청한다
    assert [a["action"]["name"] for a in record.approvals] == ["publish_schedule"]
    assert record.approvals[0]["action"]["args"]["draft_id"] == f"D-{week}-01"
    assert record.outcome == expected
    assert (state_dir / "published" / f"{week}.json").exists() == (answer == "y")
    last = record.tool_calls[-1]
    assert (last["name"], last["agent"]) == ("publish_schedule", "followup")
    assert [d["kind"] for d in record.deliverables] == (["notice"] if answer == "y" else [])


# ---- 이슈 #9: 주간 작성 → 공지 승인 → 긴급 휴무 → 그 칸만 바뀐 공지 승인 ----------------------

BRUNCH = EXAMPLES / "282brunch" / "agent" / "shift_scheduler"


def test_weekly_publish_then_urgent_absence_changes_only_that_cell(state_dir, monkeypatch):
    from restaurant_agent.core.events import Event
    from restaurant_agent.features.shift_scheduler import data as D

    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH))
    profile = OwnerProfile.load(EXAMPLES / "owner_profile.json")
    weekly = next(e for e in load_events(BRUNCH / "events.jsonl") if e.id == "ss282-003")
    week = weekly.payload["week_start"]

    # 1) 주간 근무표 작성 → 공지 승인
    model = ScriptedModel(messages=_script(week, weekly.occurred_at.isoformat()))
    record = run_event(build_agent(profile, model=model, features=[FEATURE]), weekly, "y")
    assert record.outcome == "acted"
    before = D.load_schedule(week)["assignments"]

    # 2) 공지 뒤 긴급 휴무: 응우옌 티 마이(E09) 12/23 오픈조 → 그 칸만 대타
    urgent = Event(
        id="ss-urgent-test",
        type="shift_scheduler.urgent_absence",
        occurred_at="2026-12-22T20:00:00+09:00",
        payload={"staff_id": "E09", "date": "2026-12-23", "reason": "병원 진료"},
    )
    args = {
        "staff_id": "E09",
        "date": "2026-12-23",
        "reason": "병원 진료",
        "reported_at": "2026-12-22T20:00:00+09:00",
    }
    model = ScriptedModel(
        messages=iter(
            [
                _call(
                    "task", {"description": "긴급 휴무", "subagent_type": "shift_scheduler"}, "u1"
                ),
                _call("handle_urgent_absence", args, "u2"),
                _call("publish_schedule", {"draft_id": f"D-{week}-02"}, "u3"),
                AIMessage(content="대타 공지 승인됨"),
                AIMessage(content="[근무 변경] 12/23 오픈조 E09 → 대타"),
            ]
        )
    )
    record = run_event(build_agent(profile, model=model, features=[FEATURE]), urgent, "y")
    assert record.outcome == "acted"
    assert [a["action"]["name"] for a in record.approvals] == ["publish_schedule"]

    after = D.load_schedule(week)["assignments"]

    def key(a):
        return (a["date"], a["shift_id"], a["role"], a["staff_id"])

    removed = {key(a) for a in before} - {key(a) for a in after}
    added = {key(a) for a in after} - {key(a) for a in before}
    assert removed and all(k[0] == "2026-12-23" and k[3] == "E09" for k in removed)
    assert {(k[0], k[1], k[2]) for k in added} == {(k[0], k[1], k[2]) for k in removed}

    [notice] = [d for d in record.deliverables if d["kind"] == "notice"]
    lines = [x for x in notice["text"].splitlines() if x.startswith("- ")]
    assert len(lines) == 2  # 빠진 사람 + 대타에게만
    assert "병원" not in notice["text"]  # 결근 사유는 공지에 쓰지 않는다
