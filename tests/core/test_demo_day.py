"""심사위원용 데모 대본(data/examples/282brunch/demo_day/scenario.json)이 재생기와 맞는지."""

import json

from restaurant_agent.core.config import PROJECT_ROOT
from restaurant_agent.core.events import Event

SCENARIO = PROJECT_ROOT / "data" / "examples" / "282brunch" / "demo_day" / "scenario.json"
EXPECTS = {"acted", "no_action", "quiet", "rejected", "duplicate"}


def test_scenario_events_parse_and_cover_required_outcomes():
    steps = json.loads(SCENARIO.read_text(encoding="utf-8"))["steps"]
    events = [Event.model_validate(s["event"]) for s in steps]
    assert [e.occurred_at for e in events] == sorted(e.occurred_at for e in events)
    assert all(s["expect"] in EXPECTS for s in steps)
    # 요강 필수 네 종류: 행동·침묵·거절·중복
    assert {"acted", "no_action", "rejected", "duplicate"} <= {s["expect"] for s in steps}
    # 중복 장면은 앞 장면과 같은 id 여야 재생기가 duplicate 로 남긴다
    seen = set()
    for s, e in zip(steps, events, strict=True):
        assert (e.id in seen) == (s["expect"] == "duplicate"), s["scene"]
        seen.add(e.id)


def test_reject_with_note_comes_before_the_scene_that_remembers_it():
    steps = json.loads(SCENARIO.read_text(encoding="utf-8"))["steps"]
    noted = [
        i
        for i, s in enumerate(steps)
        for d in s.get("decisions", [])
        if isinstance(d, dict) and d.get("note")
    ]
    assert noted, "거절하며 한마디 하는 장면이 있어야 함"
    assert noted[0] < len(steps) - 1, "기억을 확인할 뒤 장면이 있어야 함"
