"""282 데모 데이터(12/16 마감, 포장 단위)로 데모 상황이 의도대로 판단되는지."""

import json
from pathlib import Path

import pytest

from restaurant_agent.features.sales_ordering.tools import (
    check_order_mistakes,
    recommend_order,
)

ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = ROOT / "data" / "examples" / "282brunch" / "agent" / "sales_ordering" / "demo_1216"
SCENARIOS = {
    s["id"]: s
    for s in json.loads((ROOT / "data" / "examples" / "demo_scenarios.json").read_text())[
        "scenarios"
    ]
}


@pytest.fixture(autouse=True)
def _demo_data(monkeypatch):
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(DEMO_DIR))


def test_close_recommends_in_pack_units():
    event = SCENARIOS["sales-closed"]["event"]
    rec = recommend_order.invoke({"target_date": "2026-12-17", "now": event["occurred_at"]})
    lines = [line for line in rec["lines"] if line["recommended_qty"]]
    assert lines, rec
    assert all(isinstance(line["recommended_qty"], int) for line in lines)  # 포장 몇 개
    assert {line["unit"] for line in lines} <= {"1kg 박스", "100g 팩", "1kg 팩", "1개", "500g 단"}


def test_egg_typo_is_caught_without_unit_false_alarm():
    event = SCENARIOS["order-typo"]["event"]
    p = event["payload"]
    out = check_order_mistakes.invoke(
        {
            "order_id": p["order_id"],
            "supplier": p["supplier"],
            "items": p["items"],
            "delivery_date": p["delivery_date"],
            "ordered_at": event["occurred_at"],
        }
    )
    types = {i["type"] for i in out["issues"]}
    assert "qty_outlier" in types
    assert not types & {"unit_mismatch", "price_change", "duplicate_order_id"}, out["issues"]
    assert any("160 30구 판" in i["message"] for i in out["issues"])  # 수량과 포장 단위 사이 띄움
