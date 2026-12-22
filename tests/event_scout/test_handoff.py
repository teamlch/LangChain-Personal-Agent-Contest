"""승인된 동네 일정 → 발주(기능 1)·그날 인원(기능 3) 담당의 '들어온 일'로 넘기기."""

import dataclasses
import json

import pytest

from restaurant_agent.features.event_scout import tools as T

SRC = ["공지 원문: 구미동 상가번영회 (테스트)"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TODAY", "2026-12-17")
    monkeypatch.setenv("CALENDAR_PATH", str(tmp_path / "cal.json"))
    monkeypatch.setenv("OWNER_PROFILE_PATH", "data/examples/owner_profile.json")
    real = T.Settings.load()
    monkeypatch.setattr(
        T.Settings,
        "load",
        classmethod(lambda cls: dataclasses.replace(real, runs_dir=tmp_path / "runs")),
    )
    return tmp_path / "runs" / "inbox.jsonl"


def _save(title, kind, start, location, status="scheduled", attendance=3000):
    r = T.save_calendar_event.invoke(
        {
            "title": title,
            "kind": kind,
            "start": start,
            "location": location,
            "sources": SRC,
            "expected_attendance": attendance,
            "status": status,
        }
    )
    assert r.get("event_id"), r
    return r["event_id"]


def _inbox(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_approved_alert_hands_off_to_order_and_staff(env):
    market = _save(
        "구미동 탄천변 겨울 플리마켓", "local_festival", "2026-12-19T10:00", "분당구 구미동 탄천변"
    )
    out = T.deliver_alert("플리마켓", "토요일 손님 늘어남", [market])
    assert {h["to"] for h in out["handoffs"]} == {"sales_ordering", "shift_scheduler"}
    lines = {x["type"]: x for x in _inbox(env)}
    order = lines["sales_ordering.demand_change"]["payload"]
    staff = lines["shift_scheduler.demand_change"]["payload"]
    assert order["date"] == staff["date"] == "2026-12-19"
    assert order["demand_adjustment_pct"] > 0
    assert staff["dine_in_pct"] > 0 and staff["delivery_pct"] < 0


def test_same_event_again_keeps_ids_so_inbox_drops_duplicates(env):
    market = _save(
        "구미동 탄천변 겨울 플리마켓", "local_festival", "2026-12-19T10:00", "분당구 구미동 탄천변"
    )
    first = [h["id"] for h in T.hand_off_demand([market])]
    again = [h["id"] for h in T.hand_off_demand([market])]
    assert first == again  # 자동 실행기가 같은 id 를 중복으로 거른다
    # 날짜가 바뀌면 새 id → 다시 처리
    _save(
        "구미동 탄천변 겨울 플리마켓",
        "local_festival",
        "2026-12-20T10:00",
        "분당구 구미동 탄천변",
        "changed",
    )
    moved = [h["id"] for h in T.hand_off_demand([market])]
    assert set(moved).isdisjoint(first)


def test_road_closure_hands_off_decrease(env):
    road = _save(
        "구미로 상수도 공사",
        "road_closure",
        "2026-12-22T09:00",
        "분당구 구미동 구미로",
        attendance=None,
    )
    out = T.hand_off_demand([road])
    order = next(h for h in out if h["to"] == "sales_ordering")
    assert "발주" in order["title"]
    payload = next(x for x in _inbox(env) if x["type"] == "sales_ordering.demand_change")["payload"]
    assert payload["demand_adjustment_pct"] < 0


def test_tentative_and_past_events_are_not_handed_off(env):
    maybe = _save(
        "구미동 플리마켓(미확정)",
        "local_festival",
        "2026-12-19T10:00",
        "분당구 구미동",
        "tentative",
    )
    assert T.hand_off_demand([maybe]) == []
    assert not env.exists()


def test_cancelled_event_hands_off_back_to_normal(env):
    market = _save(
        "구미동 탄천변 겨울 플리마켓", "local_festival", "2026-12-19T10:00", "분당구 구미동 탄천변"
    )
    _save(
        "구미동 탄천변 겨울 플리마켓",
        "local_festival",
        "2026-12-19T10:00",
        "분당구 구미동 탄천변",
        "cancelled",
    )
    out = T.hand_off_demand([market])
    assert {h["to"] for h in out} == {"sales_ordering", "shift_scheduler"}
    payloads = [x["payload"] for x in _inbox(env)]
    assert all(p["status"] == "cancelled" for p in payloads)
    assert next(p for p in payloads if "demand_adjustment_pct" in p)["demand_adjustment_pct"] == 0


def test_postponed_event_with_new_title_does_not_leave_two_events(env):
    _save("구미동 탄천변 겨울 플리마켓", "local_festival", "2026-12-19T10:00", "분당구 구미동")
    again = {
        "title": "구미동 겨울 플리마켓",
        "kind": "local_festival",
        "start": "2026-12-20T10:00",
        "location": "분당구 구미동",
        "sources": SRC,
        "expected_attendance": 3000,
    }
    r = T.save_calendar_event.invoke(again)
    assert r["action"] == "possible_duplicate"
    assert r["existing"]["title"] == "구미동 탄천변 겨울 플리마켓"

    r = T.save_calendar_event.invoke(again | {"title": r["existing"]["title"], "status": "changed"})
    assert r["action"] == "updated"
    assert [e.start.day for e in T.get_store().query()] == [20]

    # 정말 다른 행사면 따로 저장할 수 있다
    r = T.save_calendar_event.invoke(again | {"is_separate_event": True})
    assert r["action"] == "created"
