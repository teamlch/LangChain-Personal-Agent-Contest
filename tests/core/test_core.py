"""공통 코어 테스트. API 키 없이 돈다 (모델 호출 없음)."""

from pathlib import Path

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.events import dedupe, load_events
from restaurant_agent.core.feature import discover_features
from restaurant_agent.core.profile import OwnerProfile

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "data" / "examples"


def test_profile_loads():
    profile = OwnerProfile.load(EXAMPLES / "owner_profile.json")
    assert profile.region
    assert profile.goal in profile.to_prompt()


def test_example_events_load_and_dedupe():
    events = [e for p in EXAMPLES.glob("*/events.jsonl") for e in load_events(p)]
    assert events
    unique = list(dedupe(events))
    assert len({e.id for e in events}) == len(unique)


def test_event_types_match_a_feature():
    names = {f.name for f in discover_features()}
    for path in EXAMPLES.glob("*/events.jsonl"):
        for event in load_events(path):
            assert event.feature in names, f"{path}: {event.type}"


def test_features_are_discovered():
    names = [f.name for f in discover_features()]
    assert "sales_ordering" in names
    assert "event_scout" in names
    assert "shift_scheduler" in names


def test_approval_tools_exist_in_feature():
    for f in discover_features():
        tool_names = {t.name for t in f.tools}
        missing = set(f.approval_required) - tool_names
        assert not missing, f"{f.name}: {missing}"


def test_agent_builds_without_api_key():
    profile = OwnerProfile.load(EXAMPLES / "owner_profile.json")
    model = GenericFakeChatModel(messages=iter([AIMessage(content="[NO_ACTION] test")]))
    agent = build_agent(profile, model=model)
    assert agent is not None
