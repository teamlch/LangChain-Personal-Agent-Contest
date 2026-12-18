"""사장님 화면 '근무표' 메뉴: 읽기 전용 화면 데이터와 /api/schedule."""

import pytest
from fastapi.testclient import TestClient

from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.shift_scheduler import view as V

BRUNCH = D.PROJECT_ROOT / "data" / "examples" / "282brunch" / "agent" / "shift_scheduler"
WEEK = "2026-12-14"


@pytest.fixture(autouse=True)
def brunch(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH))
    monkeypatch.setenv("SHIFT_SCHEDULER_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


def test_published_week_as_staff_by_day_grid():
    v = V.week_view(WEEK)
    assert v["source"] == "published"
    assert [d["weekday"] for d in v["days"]] == ["월", "화", "수", "목", "금", "토", "일"]
    schedule = D.load_schedule(WEEK)
    worked = {(a["staff_id"], a["date"]) for a in schedule["assignments"]}
    cells = {(s["staff_id"], ds) for s in v["staff"] for ds in s["cells"]}
    assert cells == worked
    kitchen_first = [s["role"] for s in v["staff"]]
    assert kitchen_first == sorted(kitchen_first, key=lambda r: {"주방": 0, "홀": 1}.get(r, 9))
    assert any(s["day_worker"] for s in v["staff"])


def test_shortage_matches_needs():
    v = V.week_view(WEEK)
    for g in v["shortages"]:
        assert g["have"] < g["need"]


def test_draft_and_urgent_absence_show_up(brunch):
    draft = E.generate_draft(WEEK)
    v = V.week_view(WEEK, draft["draft_id"])
    assert v["source"] == "draft" and v["draft_id"] == draft["draft_id"]
    assert [d["draft_id"] for d in V.week_view(WEEK)["drafts"]] == [draft["draft_id"]]
    assert V.list_weeks()[0]["drafts"] == 1

    D.record_urgent("E01|2026-12-19", {"status": "no_cover", "name": "강민준", "gaps": [{"x": 1}]})
    urgent = V.week_view(WEEK)["urgent_absences"]
    assert urgent == [
        {"date": "2026-12-19", "staff_id": "E01", "name": "강민준", "status": "no_cover", "gaps": 1}
    ]


def test_week_with_only_draft_shows_latest_draft():
    """공지 전이면 초안을 바로 보여 준다 (승인하기 전에 봐야 하므로)."""
    E.generate_draft("2026-12-21")
    latest = E.generate_draft("2026-12-21")
    v = V.week_view("2026-12-21")
    assert v["source"] == "draft" and v["draft_id"] == latest["draft_id"]
    assert not v["has_published"]
    assert any(s["cells"] for s in v["staff"])


def test_draft_replaced_by_published_one_is_superseded():
    old = E.generate_draft(WEEK)["draft_id"]
    used = E.generate_draft(WEEK)["draft_id"]
    newer = E.generate_draft(WEEK)["draft_id"]
    flags = {
        d["draft_id"]: (d["published"], d["superseded"])
        for d in V._drafts_for(WEEK, {"source_draft_id": used})
    }
    assert flags == {old: (False, True), used: (True, False), newer: (False, False)}


def test_default_week_follows_agent_today(monkeypatch):
    E.generate_draft("2026-12-21")
    monkeypatch.setenv("AGENT_TODAY", "2026-12-23")
    assert V.default_week() == "2026-12-21"
    monkeypatch.setenv("AGENT_TODAY", "2026-12-17")
    assert V.default_week() == WEEK


def test_view_does_not_write_state(brunch):
    V.week_view(WEEK)
    V.list_weeks()
    assert not brunch.exists() or not any(brunch.rglob("*"))


def test_unknown_draft_raises():
    with pytest.raises(KeyError):
        V.week_view(WEEK, "nope")


def test_api_schedule(monkeypatch):
    monkeypatch.setenv("AGENT_TODAY", "2026-12-17")
    from restaurant_agent.web import api

    client = TestClient(api.app)
    body = client.get("/api/schedule").json()
    assert body["week_start"] == WEEK and body["source"] == "published"
    assert client.get(f"/api/schedule?week={WEEK}&draft=nope").status_code == 404
    assert client.get("/api/schedule?week=bad").status_code == 422
