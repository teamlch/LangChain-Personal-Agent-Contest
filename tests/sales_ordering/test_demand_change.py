"""동네 일정(하루짜리 수요 변화) → 발주 반영 (이슈 30, 모델 없이)."""

from pathlib import Path

import pytest

from restaurant_agent.features.sales_ordering import tools as T

DEMO_DIR = (
    Path(__file__).resolve().parents[2] / "data/examples/282brunch/agent/sales_ordering/demo_1216"
)

NOW = "2026-12-17T10:00:00+09:00"
BREAD, BAKERY = "우유식빵(샌드위치용)", "미금베이커리"


@pytest.fixture(autouse=True)
def _brunch_data(monkeypatch):
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(DEMO_DIR))


def _reflect(pct, status="", day="2026-12-19"):
    return T.reflect_demand_change.invoke(
        {
            "date": day,
            "demand_adjustment_pct": pct,
            "event_title": "플리마켓",
            "calendar_event_id": "cal-1",
            "status": status,
            "now": NOW,
            "safety_stock_pct": 10,
            "max_waste_pct": 4,
        }
    )


def _rec(day="2026-12-19", pct=0):
    return T.recommend_order.invoke(
        {
            "target_date": day,
            "demand_adjustment_pct": pct,
            "safety_stock_pct": 10,
            "max_waste_pct": 4,
            "now": NOW,
        }
    )


def _qty(rec, item):
    return next(x for x in rec["lines"] if x["item"] == item)["recommended_qty"]


def test_one_day_event_adds_only_that_days_usage():
    """% 를 납품분 전체(여러 날)에 곱하지 않고, 그날 하루 더 쓰는 양만 더한다."""
    usual, whole = _rec(), _rec(pct=30)
    out = _reflect(30)
    assert out["status"] == "ok" and out["recorded"]
    after = _rec()
    for line in after["lines"]:
        item = line["item"]
        assert _qty(after, item) >= _qty(usual, item)
        assert _qty(after, item) <= _qty(whole, item)
    assert any(_qty(after, i["item"]) < _qty(whole, i["item"]) for i in after["lines"])
    assert any("플리마켓 → 더 쓸 양" in n for x in after["lines"] for n in x["notes"])


def test_event_reaches_items_not_delivered_that_day():
    """그날 배송이 없는 품목도 그날을 책임지는 앞 납품분에 반영된다."""
    out = _reflect(30)
    items = T._items()
    day = T._d("2026-12-19")
    for g in out["at_close"]:
        for line in g["lines"]:
            info = items[line["item"]]
            assert T._d(g["delivery_date"]) <= day
            if info.delivery_days and day.weekday() not in info.delivery_days:
                assert T._d(g["delivery_date"]) < day


def test_already_ordered_gets_add_on_draft_and_no_double_count():
    usual = _rec()
    T.submit_order_draft.invoke(
        {
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": _qty(usual, BREAD), "unit": "20매 봉"}],
            "delivery_date": "2026-12-19",
        }
    )
    out = _reflect(40)
    add = next(g for g in out["add_orders"] if g["supplier"] == BAKERY)
    extra = next(i for i in add["items"] if i["item"] == BREAD)
    assert extra["qty"] > 0
    T.submit_order_draft.invoke(
        {"supplier": BAKERY, "items": add["items"], "delivery_date": "2026-12-19"}
    )
    # 같은 일정이 다시 와도, 마감 추천이 와도 더 시키지 않는다
    assert not any(g["supplier"] == BAKERY for g in _reflect(40)["add_orders"])
    assert _qty(_rec(), BREAD) == 0


def test_decrease_corrects_order_already_placed_and_cancel_restores():
    usual = _rec()
    placed = _qty(usual, BREAD)
    T.submit_order_draft.invoke(
        {
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": placed, "unit": "20매 봉"}],
            "delivery_date": "2026-12-19",
        }
    )
    out = _reflect(-50)
    fix = next(g for g in out["corrections"] if g["supplier"] == BAKERY)
    change = next(c for c in fix["changes"] if c["item"] == BREAD)
    assert change["from"] == placed and change["to"] < placed
    assert fix["correction_of"].startswith("DRAFT-")

    # 취소되면 같은 일정 기록이 지워져 원래대로
    _reflect(-50, status="cancelled")
    assert T._recorded_adjustments()["calendar|cal-1"]["less_usage"] == {}
    assert _qty(_rec(), BREAD) == 0  # 원래 수량 발주가 그대로라 더 시킬 것 없음


def test_daily_close_does_not_apply_calendar_pct_twice():
    _reflect(30)
    once = _rec()
    twice = _rec(pct=30)  # 메인 에이전트가 공용 캘린더 % 를 또 넘긴 경우
    assert "calendar_note" in twice
    assert [_qty(twice, x["item"]) for x in twice["lines"]] == [
        _qty(once, x["item"]) for x in once["lines"]
    ]


def test_past_day_is_skipped_and_nothing_recorded():
    out = _reflect(30, day="2026-12-16")
    assert out["status"] == "skipped"
    assert not T.usage_adjustments_path().exists()
