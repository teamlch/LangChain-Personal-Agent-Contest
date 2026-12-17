"""동네 일정으로 바쁠 날 인원 점검 (기능 2 → 기능 3 넘김)."""

from pathlib import Path

import pytest

from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.shift_scheduler.tools import check_event_staffing

BRUNCH = Path(__file__).resolve().parents[2] / "data" / "examples" / "282brunch"


@pytest.fixture(autouse=True)
def brunch(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH / "agent" / "shift_scheduler"))
    monkeypatch.setenv("SHIFT_SCHEDULER_STATE_DIR", str(tmp_path / "state"))


def test_busy_day_finds_hall_shortage_from_event():
    r = check_event_staffing.invoke(
        {"date": "2026-12-17", "delivery_pct": 0, "dine_in_pct": 30, "total_pct": 15}
    )
    assert r["status"] == "short" and r["source"] == "공지된 근무표"
    gap = next(s for s in r["shortages"] if s["role"] == "홀")
    assert gap["from_event"] >= 1 and gap["need"] > gap["usual"]
    assert r["call_suggestions"] and r["call_suggestions"][0]["estimated_cost_krw"] > 0


def test_no_change_means_enough_or_only_old_gaps():
    r = E.check_event_staffing("2026-12-17", 0, 0, 0)
    assert all(s["from_event"] == 0 for s in r.get("shortages", []))


def test_closed_day_and_week_without_schedule():
    assert E.check_event_staffing("2026-12-21", 0, 20, 10)["status"] == "closed"  # 월요일 휴무
    r = E.check_event_staffing("2026-12-26", -6, 22, 9)
    assert r["status"] == "no_schedule"
    assert any(n["need"] > n["usual"] for n in r["needs"])
