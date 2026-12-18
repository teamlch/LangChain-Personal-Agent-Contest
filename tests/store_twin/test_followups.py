"""리뷰 후속: 근무표 결과에 매출·발주 영향, 결근 취소 → 되돌리기, 호출 거절 → 발주 줄이기 (모델 없이)."""

from datetime import UTC, datetime, timedelta

from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.store_twin import tools as TT

from .conftest import BRUNCH

FRI_CLOSE = "2026-12-18T15:10:00+09:00"


def _absent(staff_id, day, reported_at, reason=""):
    return E.plan_urgent_absence(staff_id, day, None, reason, reported_at)


# ---- 진범님 리뷰 후속: 근무표 결과에 영향 요약, 결근 취소 → 되돌리기 ----------------------------


def test_shift_tool_attaches_sales_impact_when_gap_left():
    from restaurant_agent.features.shift_scheduler.tools import handle_urgent_absence

    r = handle_urgent_absence.invoke(
        {"staff_id": "E01", "date": "2026-12-19", "reason": "독감", "reported_at": FRI_CLOSE}
    )
    assert r["status"] == "no_cover"
    imp = r["sales_impact"]
    assert imp["decision"] == "call"
    assert "예상 매출 손실" in imp["headline"]
    assert imp["lost_slots"] and all(s["lost_pct"] > 0 for s in imp["lost_slots"])
    assert "호출" in imp["next_step"]
    assert "독감" not in str(imp)


def test_shift_tool_no_impact_when_covered():
    from restaurant_agent.features.shift_scheduler.tools import handle_urgent_absence

    r = handle_urgent_absence.invoke(
        {"staff_id": "E06", "date": "2026-12-17", "reported_at": "2026-12-16T21:40:00+09:00"}
    )
    assert r["status"] == "covered" and "sales_impact" not in r


def test_cancel_restores_and_stops_twin():
    _absent("E01", "2026-12-19", FRI_CLOSE)
    r = E.cancel_urgent_absence("E01", "2026-12-19", "2026-12-18T20:00:00+09:00")
    assert r["status"] == "restored"
    assert TT.plan("E01", "2026-12-19")["status"] == "cancelled"
    assert E.cancel_urgent_absence("E01", "2026-12-19")["status"] == "duplicate"
    assert E.cancel_urgent_absence("E05", "2026-12-19")["status"] == "not_found"
    # 취소 뒤에는 후속 승인(호출/발주)을 묻지 않는다
    assert TT.pending_absence_followups(datetime.now(UTC) - timedelta(seconds=30)) == []


def test_cancelled_absence_not_counted_for_next_absence():
    _absent("E01", "2026-12-19", FRI_CLOSE)
    E.cancel_urgent_absence("E01", "2026-12-19")
    _absent("E08", "2026-12-19", "2026-12-18T21:00:00+09:00")
    p = TT.plan("E08", "2026-12-19")
    peak = next(s for s in p["slots"] if s["slot"] == "11:00")
    assert peak["kitchen"] == "3"  # 강민준이 다시 나오므로 주방 3명


def test_cancel_after_cover_published_keeps_cover():
    from restaurant_agent.features.shift_scheduler.tools import _publish

    r = _absent("E06", "2026-12-17", "2026-12-16T21:40:00+09:00")
    _publish(r["draft_id"])
    assert E.cancel_urgent_absence("E06", "2026-12-17")["status"] == "cover_kept"


def test_cancel_after_cut_asks_revert_and_restores_order(monkeypatch, brunch_env):
    from restaurant_agent.features.sales_ordering import tools as so

    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    _absent("E01", "2026-12-19", FRI_CLOSE)
    applied = TT._apply_cut("E01", "2026-12-19")
    assert applied["status"] == "applied"
    assert so._usage_adjustments()  # 기능 1 에 덜 쓸 양이 기록됨

    since = datetime.now(UTC) - timedelta(seconds=5)
    E.cancel_urgent_absence("E01", "2026-12-19", "2026-12-18T20:00:00+09:00")
    eff = TT.cancellation_effects("E01", "2026-12-19")
    assert eff["order_cut_applied"] and not eff["call_requested"]
    [f] = TT.pending_absence_followups(since)
    assert f.name == "revert_absence_order_cut"
    out = f.execute()
    assert out["status"] == "reverted" and out["add_back"]
    assert not so._usage_adjustments()  # 마감 추천이 다시 평소대로
    memo = open(out["file"], encoding="utf-8").read()
    assert "결근 취소" in memo and "강민준" not in memo
    from restaurant_agent.core.deliverable import build_all

    cards = build_all(f.name, {}, out, "282브런치&샐러드")
    assert cards and all(c["kind"] == "order" and "추가 발주" in c["title"] for c in cards)
    assert {c["to"] for c in cards} == {a["supplier"] for a in out["add_back"] if a["qty"]}
    assert all("강민준" not in c["text"] and "발주 부탁드립니다" in c["text"] for c in cards)
    assert TT._revert_cut("E01", "2026-12-19")["status"] == "nothing_to_revert"


def test_cancel_after_call_reports_call_cancel(brunch_env):
    _absent("E01", "2026-12-19", FRI_CLOSE)
    TT._request_call("E01", "2026-12-19")
    from restaurant_agent.features.shift_scheduler.tools import cancel_urgent_absence

    r = cancel_urgent_absence.invoke({"staff_id": "E01", "date": "2026-12-19"})
    assert r["status"] == "restored"
    assert any("호출 취소" in t for t in r["twin_effects"]["todo"])


def test_prompt_falls_back_to_cut_when_call_rejected():
    from restaurant_agent.features.store_twin.prompts import SYSTEM_PROMPT

    assert "request_on_call_staff`)이 거절되면" in SYSTEM_PROMPT


# ---- 호출 거절 → 줄인 발주서: 모델이 아니라 코드(core 대안)로 보장 ---------------------------


def _run_with_twin(profile_path=None):
    from langchain_core.messages import AIMessage

    from restaurant_agent.core.agent import build_agent
    from restaurant_agent.core.events import Event
    from restaurant_agent.core.profile import OwnerProfile
    from restaurant_agent.core.runner import EventRun
    from restaurant_agent.features.store_twin import FEATURE
    from tests.core.test_flow import ScriptedModel

    from .conftest import ROOT

    profile = OwnerProfile.load(ROOT / "data" / "examples" / "owner_profile.json")
    model = ScriptedModel(messages=iter([AIMessage(content="결근 처리 끝")]))
    event = Event(
        id="t-absence",
        type="shift_scheduler.urgent_absence",
        occurred_at=FRI_CLOSE,
        payload={"staff_id": "E01", "date": "2026-12-19"},
    )
    return EventRun(build_agent(profile, model=model, features=[]), event, features=[FEATURE])


def test_rejecting_call_followup_asks_cut_order_next():
    from restaurant_agent.core.runner import APPROVE, reject

    run = _run_with_twin()
    _absent("E01", "2026-12-19", FRI_CLOSE)
    pending = run.start()
    assert [p["name"] for p in pending] == ["request_on_call_staff"]
    nxt = run.resume([reject("부르지 마")])
    assert [p["name"] for p in nxt] == ["apply_absence_order_cut"]
    assert "일용직을 부르지 않으면" in nxt[0]["description"]
    assert run.resume([APPROVE]) is None
    rec = run.record()
    assert [(a["name"], a["approved"]) for a in run.after] == [
        ("request_on_call_staff", False),
        ("apply_absence_order_cut", True),
    ]
    assert "거절: " in rec.final_answer and "승인: " in rec.final_answer
    assert TT.plan("E01", "2026-12-19")["already_applied"]


def test_rejecting_both_ends_without_third_question():
    from restaurant_agent.core.runner import reject

    run = _run_with_twin()
    _absent("E01", "2026-12-19", FRI_CLOSE)
    run.start()
    assert [p["name"] for p in run.resume([reject()])] == ["apply_absence_order_cut"]
    assert run.resume([reject()]) is None
    assert run.done


def test_call_rejected_during_run_followup_offers_cut_instead():
    """모델이 실행 중 올린 호출을 사장님이 거절했으면, 끝난 뒤에는 호출 대신 줄인 발주서를 묻는다."""
    from restaurant_agent.core.runner import reject

    run = _run_with_twin()
    _absent("E01", "2026-12-19", FRI_CLOSE)
    run.approvals = [
        {"action": {"name": "request_on_call_staff", "args": {}}, "decision": reject()}
    ]
    pending = run._check_followups()
    assert [p["name"] for p in pending] == ["apply_absence_order_cut"]


def test_call_approved_no_cut_fallback():
    from restaurant_agent.core.runner import APPROVE

    run = _run_with_twin()
    _absent("E01", "2026-12-19", FRI_CLOSE)
    run.start()
    assert run.resume([APPROVE]) is None


# ---- 사장님 말 '일용직은 부르지 마' 를 모델 없이 코드가 지킴 -----------------------------------


def test_owner_note_detects_day_worker_ban():
    from restaurant_agent.core.profile import owner_forbids_day_workers

    assert owner_forbids_day_workers([{"text": "일용직은 부르지 마. 발주 줄여서 버틴다"}])
    assert owner_forbids_day_workers([{"text": "단기 알바 쓰지 마"}])
    assert not owner_forbids_day_workers([{"text": "일용직 불러도 돼"}])
    assert not owner_forbids_day_workers([{"text": "우유는 부르지 마"}])
    assert not owner_forbids_day_workers([])


def test_owner_note_latest_day_worker_rule_wins():
    """진범 리뷰(PR 33): 단어 포함만 보면 생기던 오판 4가지."""
    from restaurant_agent.core.profile import owner_forbids_day_workers

    ban = {"at": "2026-12-12T10:00:00", "text": "일용직은 부르지 마"}
    lifted = {"at": "2026-12-19T10:00:00", "text": "이제 일용직 불러도 돼"}
    assert not owner_forbids_day_workers([ban, lifted])
    assert owner_forbids_day_workers([lifted, {**ban, "at": "2026-12-20T09:00:00"}])
    # 이번 한 번만 하는 말은 늘 지킬 규칙이 아님
    assert not owner_forbids_day_workers([{"text": "이번엔 일용직 안 불러도 돼"}])
    assert owner_forbids_day_workers(
        [ban, {"at": "2026-12-19T10:00:00", "text": "이번엔 일용직 불러도 돼"}]
    )
    # 반대 뜻
    assert not owner_forbids_day_workers([{"text": "일용직 안 부르면 안 돼, 꼭 불러"}])
    # '쓰지 말아줘'
    assert owner_forbids_day_workers([{"text": "일용직 쓰지 말아줘"}])
    # 시각이 없으면 저장된 순서(나중 것이 최근)
    assert not owner_forbids_day_workers([{"text": "일용직 쓰지 마"}, {"text": "일용직 써도 돼"}])


def test_owner_note_blocks_call_even_if_model_forgets(monkeypatch, tmp_path):
    """모델이 avoid_day_workers 를 안 넘겨도, 기억한 말이 있으면 대타 후보·호출 판단에서 일용직을 뺀다."""
    from restaurant_agent.core.profile import add_owner_note
    from restaurant_agent.features.shift_scheduler.tools import handle_urgent_absence

    monkeypatch.setenv("OWNER_NOTES_PATH", str(tmp_path / "notes.json"))
    add_owner_note("일용직은 부르지 마. 사람이 비면 그날 발주를 줄여서 버틴다", "긴급 결근")
    r = handle_urgent_absence.invoke(
        {"staff_id": "E01", "date": "2026-12-19", "reported_at": FRI_CLOSE}
    )
    assert "E10" not in str(r.get("covers", []))
    p = TT.plan("E01", "2026-12-19")
    assert p["decision"] == "cut_order"
    names = [
        f.name for f in TT.pending_absence_followups(datetime.now(UTC) - timedelta(seconds=30))
    ]
    assert "request_on_call_staff" not in names
