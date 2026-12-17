"""웹 API: 매장·캘린더·실행(승인 대기 → 승인) 흐름. 가짜 모델이라 API 키 없이 돈다."""

import dataclasses
import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from restaurant_agent.core.agent import build_agent
from restaurant_agent.web import api
from tests.core.test_flow import ScriptedModel, _order_script

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"


@pytest.fixture
def client(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    shutil.copy(EXAMPLES / "owner_profile.json", profile)
    shutil.copy(EXAMPLES / "calendar_events.json", tmp_path / "cal.json")
    monkeypatch.delenv("STORE_REGION", raising=False)
    monkeypatch.setenv("STORE_LOCATION_PATH", str(tmp_path / "loc.json"))
    real = api.Settings.load()
    settings = dataclasses.replace(
        real, profile_path=profile, runs_dir=tmp_path / "runs", calendar_path=tmp_path / "cal.json"
    )
    monkeypatch.setattr(api, "_settings", lambda: settings)
    api._AGENT_CACHE.clear()
    api._LIVE.clear()
    api._AUTO.clear()
    return TestClient(api.app)


def test_store_and_move_location(client, tmp_path):
    store = client.get("/api/store").json()
    assert store["location"]["district"] == "성남시"  # 기본 프로필: 282브런치 (분당구 구미동)
    assert "탄천종합운동장" in store["location"]["nearby_venues"]

    before = (tmp_path / "profile.json").read_text(encoding="utf-8")
    moved = client.put("/api/store/location", json={"address": "서울 송파구 잠실동"}).json()
    assert "KSPO DOME" in moved["location"]["nearby_venues"] and moved["location_source"] == "local"
    assert client.get("/api/store").json()["location"]["district"] == "송파구"
    # 공용 프로필 파일은 그대로, 위치는 로컬 파일에
    assert (tmp_path / "profile.json").read_text(encoding="utf-8") == before
    assert (
        json.loads((tmp_path / "loc.json").read_text(encoding="utf-8"))["address"]
        == "서울 송파구 잠실동"
    )

    reset = client.delete("/api/store/location").json()
    assert reset["location"]["district"] == "성남시" and reset["location_source"] == "profile"


def test_calendar_and_adjustment(client):
    events = client.get("/api/calendar", params={"start": "2026-12-15", "days": 14}).json()[
        "events"
    ]
    assert {e["kind"] for e in events} >= {"national_team_match", "kpop_concert"}
    days = client.get("/api/calendar/adjustment", params={"start": "2026-12-20", "days": 2}).json()[
        "days"
    ]
    assert days[0] == {"date": "2026-12-20", "total": 31.0, "delivery": 35.0, "dine_in": 25.0}
    assert days[1]["total"] == 0


def test_features_list_examples(client):
    features = {f["name"]: f for f in client.get("/api/features").json()["features"]}
    assert "sales_ordering" in features and features["sales_ordering"]["example_events"]


def _wait(client, run_id, until, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/live-runs/{run_id}").json()
        if run["status"] in until:
            return run
        time.sleep(0.05)
    raise AssertionError(run)


@pytest.mark.parametrize(("approve", "outcome"), [(True, "acted"), (False, "rejected")])
def test_live_run_waits_for_approval(client, monkeypatch, approve, outcome):
    profile = api._profile()
    agent = build_agent(profile, model=ScriptedModel(messages=_order_script()))
    monkeypatch.setattr(api, "_agent", lambda: agent)

    run = client.post("/api/live-runs", json={"type": "sales_ordering.order_placed"}).json()
    run = _wait(client, run["id"], {"waiting_approval", "error"})
    assert run["status"] == "waiting_approval", run["error"]
    assert [p["name"] for p in run["pending"]] == ["submit_order_draft"]

    assert (
        client.post(
            f"/api/live-runs/{run['id']}/decision", json={"approve": [True, True]}
        ).status_code
        == 422
    )
    client.post(f"/api/live-runs/{run['id']}/decision", json={"approve": [approve]})
    run = _wait(client, run["id"], {"done", "error"})
    assert run["record"]["outcome"] == outcome
    assert client.get("/api/runs").json()["runs"][0]["outcome"] == outcome


def test_demo_scenarios_are_runnable_events(client):
    from restaurant_agent.core.feature import discover_features

    features = {f.name for f in discover_features()}
    scenarios = client.get("/api/scenarios").json()["scenarios"]
    assert len([s for s in scenarios if s["ready"]]) >= 5  # 제출 실행 기록 5건 이상
    assert len({s["id"] for s in scenarios}) == len(scenarios)
    for s in scenarios:
        assert s["title"] and s["situation"] and s["expect"]
        assert s["event"]["type"].split(".")[0] == s["feature"] in features


def test_alerts_include_related_calendar_events(client, tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    event_id = client.get("/api/calendar", params={"start": "2026-12-15", "days": 14}).json()[
        "events"
    ][0]["id"]
    (runs / "alerts.jsonl").write_text(
        json.dumps({"title": "t", "body": "b", "event_ids": [event_id, "gone"]}) + "\n",
        encoding="utf-8",
    )
    [alert] = client.get("/api/alerts").json()["alerts"]
    assert [e["id"] for e in alert["events"]] == [event_id]


def test_live_run_keeps_title(client, monkeypatch):
    agent = build_agent(api._profile(), model=ScriptedModel(messages=_order_script()))
    monkeypatch.setattr(api, "_agent", lambda: agent)
    run = client.post(
        "/api/live-runs", json={"type": "sales_ordering.order_placed", "title": "발주 점검"}
    ).json()
    assert run["title"] == "발주 점검"
    run = _wait(client, run["id"], {"waiting_approval", "error"})
    client.post(f"/api/live-runs/{run['id']}/decision", json={"approve": [False]})
    run = _wait(client, run["id"], {"done", "error"})
    assert client.get("/api/runs").json()["runs"][0]["title"] == "발주 점검"


def test_shift_scenarios_use_282_requests(client):
    """근무표 데모 상황은 282 근무표 데이터(.env.example 의 SHIFT_SCHEDULER_DATA_DIR)에 있는 요청을 쓴다."""
    requests = (EXAMPLES / "282brunch" / "agent" / "shift_scheduler" / "requests.jsonl").read_text(
        encoding="utf-8"
    )
    for s in client.get("/api/scenarios").json()["scenarios"]:
        rid = s["event"]["payload"].get("request_id")
        if s["feature"] == "shift_scheduler" and rid:
            assert f'"request_id": "{rid}"' in requests, rid


def test_inbox_event_is_picked_up_by_autopilot(client, monkeypatch):
    agent = build_agent(api._profile(), model=ScriptedModel(messages=_order_script()))
    monkeypatch.setattr(api, "_agent", lambda: agent)
    queued = client.post(
        "/api/inbox",
        json={"type": "sales_ordering.order_placed", "title": "발주 점검", "label": "발주 앱"},
    ).json()
    assert queued["enabled"] is True
    api._autopilot().step()  # 서버에선 백그라운드 스레드가 몇 초마다 부른다
    [entry] = client.get("/api/autopilot").json()["activity"]
    assert (entry["title"], entry["label"], entry["event_id"]) == (
        "발주 점검",
        "발주 앱",
        queued["queued"],
    )
    run = _wait(client, entry["run_id"], {"waiting_approval", "error"})
    assert run["status"] == "waiting_approval" and run["title"] == "발주 점검"


def test_demo_endpoint_sets_virtual_clock(client, monkeypatch):
    monkeypatch.setattr(api.Autopilot, "start", lambda self: None)  # 스레드 없이 상태만
    snap = client.post("/api/autopilot/demo").json()
    assert snap["mode"] == "demo" and snap["now"].startswith("2026-12-16T06:00")
    assert snap["upcoming"][0]["title"] == "아침 동네 일정 점검"
    assert client.delete("/api/autopilot/demo").json()["mode"] == "live"


def test_waiting_approval_survives_restart(client, monkeypatch, tmp_path):
    """승인 대기 중에 서버를 다시 켜도 같은 실행을 승인해 끝내고, 결과물이 남는다."""
    script = _order_script()  # 재시작 전후 모델이 같은 대본을 이어 읽는다
    agents = {}

    def boot():
        agents["a"] = build_agent(
            api._profile(), model=ScriptedModel(messages=script), checkpointer=api._saver()
        )

    boot()
    monkeypatch.setattr(api, "_agent", lambda: agents["a"])
    run = client.post(
        "/api/live-runs", json={"type": "sales_ordering.order_placed", "title": "발주 확인"}
    ).json()
    run = _wait(client, run["id"], {"waiting_approval", "error"})
    assert run["status"] == "waiting_approval", run["error"]

    # 재시작: 메모리를 비우고 파일에서 다시 읽는다
    api._LIVE.clear()
    api._SAVERS.clear()
    boot()
    assert api._restore_live() == 1
    restored = client.get(f"/api/live-runs/{run['id']}").json()
    assert restored["status"] == "waiting_approval" and restored["title"] == "발주 확인"
    assert [p["name"] for p in restored["pending"]] == ["submit_order_draft"]

    client.post(f"/api/live-runs/{run['id']}/decision", json={"approve": [True]})
    done = _wait(client, run["id"], {"done", "error"})
    assert done["status"] == "done", done["error"]
    assert done["record"]["outcome"] == "acted"
    assert [d["kind"] for d in done["record"]["deliverables"]] == ["order"]
    # 끝난 실행은 대기 목록과 대화 상태에서 지운다
    assert json.loads((tmp_path / "runs" / "pending_runs.json").read_text(encoding="utf-8")) == {}
    assert not api._saver().storage


def test_briefing_lists_waiting_approval_then_ready_text(client, monkeypatch):
    agent = build_agent(api._profile(), model=ScriptedModel(messages=_order_script()))
    monkeypatch.setattr(api, "_agent", lambda: agent)
    assert client.get("/api/briefing").json()["asks"] == []

    run = client.post("/api/live-runs", json={"type": "sales_ordering.order_placed"}).json()
    run = _wait(client, run["id"], {"waiting_approval", "error"})
    b = client.get("/api/briefing").json()
    assert [a["run_id"] for a in b["asks"]] == [run["id"]]
    assert "발주 넣기" in b["asks"][0]["lines"][0]["sentence"]
    assert "결정하실 일 1개" in b["headline"] and "1. " in b["text"]

    client.post(f"/api/live-runs/{run['id']}/decision", json={"approve": [True]})
    _wait(client, run["id"], {"done", "error"})
    b = client.get("/api/briefing").json()
    assert b["asks"] == [] and b["ready"] and b["ready"][0]["kind"] == "order"


def test_reject_with_owner_words_is_remembered(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OWNER_NOTES_PATH", str(tmp_path / "notes.json"))
    agent = build_agent(api._profile(), model=ScriptedModel(messages=_order_script()))
    monkeypatch.setattr(api, "_agent", lambda: agent)
    run = client.post("/api/live-runs", json={"type": "sales_ordering.order_placed"}).json()
    run = _wait(client, run["id"], {"waiting_approval", "error"})

    client.post(
        f"/api/live-runs/{run['id']}/decision",
        json={"approve": [False], "note": "이번 주는 장터 때문에 이 양이 맞아요"},
    )
    run = _wait(client, run["id"], {"done", "error"})
    assert run["record"]["outcome"] == "rejected"
    assert (
        "사장님 말: 이번 주는 장터 때문에" in run["record"]["approvals"][0]["decision"]["message"]
    )

    notes = client.get("/api/owner-notes").json()["notes"]
    assert [n["text"] for n in notes] == ["이번 주는 장터 때문에 이 양이 맞아요"]
    assert "발주 넣기" in notes[0]["about"]
    assert "이번 주는 장터 때문에 이 양이 맞아요" in api._profile().to_prompt()
    assert client.get("/api/briefing").json()["remembered"][0]["id"] == notes[0]["id"]

    assert client.delete(f"/api/owner-notes/{notes[0]['id']}").json()["notes"] == []
    assert client.delete("/api/owner-notes/nope").status_code == 404
