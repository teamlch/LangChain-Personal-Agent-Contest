from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BRUNCH = ROOT / "data" / "examples" / "282brunch"


@pytest.fixture(autouse=True)
def brunch_env(tmp_path, monkeypatch):
    """282브런치 근무표·발주 데이터, 상태·발주서 폴더는 테스트마다 새로."""
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH / "agent" / "shift_scheduler"))
    monkeypatch.setenv(
        "SALES_ORDERING_DATA_DIR", str(BRUNCH / "agent" / "sales_ordering" / "demo_1216")
    )
    monkeypatch.setenv("STORE_TWIN_DATA_DIR", str(BRUNCH))
    monkeypatch.setenv("SHIFT_SCHEDULER_STATE_DIR", str(tmp_path / "shift_state"))
    monkeypatch.delenv("STORE_TWIN_STATE_DIR", raising=False)
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path / "order_drafts"))
    monkeypatch.setenv("OWNER_PROFILE_PATH", str(ROOT / "data" / "examples" / "owner_profile.json"))
    # 사장님 알림은 실제 runs/alerts.jsonl 대신 테스트 폴더에
    from restaurant_agent.features.store_twin import tools as TT

    monkeypatch.setattr(TT, "_alerts_path", lambda: tmp_path / "alerts.jsonl")
    return tmp_path
