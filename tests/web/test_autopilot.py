"""자동 실행: 정기 일정 규칙, 받은편지함, 중복, 빨리감기 데모. 가짜 실행으로 모델 없이 돈다."""

import json
from datetime import date, datetime
from pathlib import Path

from restaurant_agent.core.calendar import KST
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.core.schedule import plan, plan_day
from restaurant_agent.web.autopilot import Autopilot, load_timeline

ROOT = Path(__file__).resolve().parents[2]
BRUNCH = OwnerProfile.load(ROOT / "data" / "examples" / "owner_profile.json")


def _kst(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=KST)


def test_brunch_routine_follows_hours_and_closed_day():
    wed = plan_day(BRUNCH, date(2026, 12, 16))
    assert [(p.at.strftime("%H:%M"), p.event.type) for p in wed] == [
        ("07:00", "event_scout.daily_scan"),  # 07:40 오픈 40분 전
        ("14:40", "sales_ordering.daily_sales_closed"),  # 14:30 마감 10분 뒤
    ]
    assert wed[1].event.payload == {"date": "2026-12-16"}
    assert plan_day(BRUNCH, date(2026, 12, 21)) == []  # 월요일 정기 휴무
    thu = plan_day(BRUNCH, date(2026, 12, 17))
    shift = next(p for p in thu if p.event.type == "shift_scheduler.weekly_schedule_due")
    assert shift.event.payload == {"week_start": "2026-12-21"}
    assert shift.at.strftime("%H:%M") == "10:00"


def test_plan_window_is_exclusive_start():
    items = plan(BRUNCH, _kst("2026-12-16T07:00"), _kst("2026-12-16T15:00"))
    assert [p.event.id for p in items] == ["auto-close-20261216"]


class Fake:
    def __init__(self):
        self.launched: list[tuple[str, str]] = []
        self.dups: list[str] = []
        self.state: dict[str, str] = {}

    def launch(self, event, title):
        run_id = f"r{len(self.launched)}"
        self.launched.append((event.id, title))
        self.state[run_id] = "running"
        return run_id

    def auto(self, tmp_path: Path) -> Autopilot:
        return Autopilot(
            launch=self.launch,
            status=lambda rid: self.state.get(rid, "done"),
            record_duplicate=lambda e, t: self.dups.append(e.id),
            profile=lambda: BRUNCH,
            state_path=tmp_path / "state.json",
            inbox_path=tmp_path / "inbox.jsonl",
            demo_pause=0,
        )

    def finish_all(self):
        for k in self.state:
            self.state[k] = "done"


def test_inbox_runs_one_at_a_time_and_skips_duplicates(tmp_path):
    fake = Fake()
    auto = fake.auto(tmp_path)
    for rid in ("a", "b", "a"):
        auto.submit({"id": rid, "type": "event_scout.tip_received", "title": rid})
    auto.step()
    assert fake.launched == [("a", "a")]
    auto.step()  # a 가 아직 실행 중이면 기다린다
    assert len(fake.launched) == 1
    fake.state["r0"] = "waiting_approval"  # 승인 대기는 막지 않는다
    auto.step()
    fake.finish_all()
    auto.step()
    assert [e for e, _ in fake.launched] == ["a", "b"] and fake.dups == ["a"]
    assert [a["outcome"] for a in auto.snapshot()["activity"] if "outcome" in a] == ["duplicate"]

    # 재시작해도 받은편지함을 처음부터 다시 읽지 않는다
    again = fake.auto(tmp_path)
    again.step()
    assert len(fake.launched) == 2


def test_disabled_does_nothing(tmp_path):
    fake = Fake()
    auto = fake.auto(tmp_path)
    auto.set_enabled(False)
    auto.submit({"id": "x", "type": "event_scout.tip_received"})
    auto.step()
    assert fake.launched == []
    assert json.loads((tmp_path / "state.json").read_text())["enabled"] is False
    auto.set_enabled(True)
    auto.step()
    assert [e for e, _ in fake.launched] == ["x"]


def test_fast_forward_demo_goes_in_time_order(tmp_path):
    fake = Fake()
    auto = fake.auto(tmp_path)
    start, end = _kst("2026-12-16T06:00"), _kst("2026-12-17T23:00")
    timeline = load_timeline(ROOT / "data" / "examples" / "demo_timeline.jsonl")
    from restaurant_agent.web.autopilot import Item

    items = timeline + [Item(p.at, p.event, p.title, p.source) for p in plan(BRUNCH, start, end)]
    auto.start_demo(items, start, end)
    for _ in range(60):
        auto.step()
        fake.finish_all()
    snap = auto.snapshot()
    assert snap["demo_done"] and snap["now"].startswith("2026-12-17T23:00")
    order = [e for e, _ in fake.launched]
    assert order[:3] == ["auto-scan-20261216", "tl-tip-market", "tl-swap-R0017"]
    assert "auto-shift-20261221" in order and "tl-order-egg" in order
    assert fake.dups == ["tl-swap-R0017"]  # 같은 교환 요청이 한 번 더 옴
    times = [a["at"] for a in reversed(snap["activity"])]
    assert times == sorted(times)
