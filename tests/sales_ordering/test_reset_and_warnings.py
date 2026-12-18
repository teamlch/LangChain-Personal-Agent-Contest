"""오래된 재고 경고 · 줄인 발주서를 평소 수량이 덮을 때 안내 · 장부 초기화 (모델 없이)."""

from pathlib import Path

import pytest

from restaurant_agent.features.sales_ordering import tools as T

DEMO_DIR = (
    Path(__file__).resolve().parents[2] / "data/examples/282brunch/agent/sales_ordering/demo_1216"
)
BREAD, BAKERY, DAY = "우유식빵(샌드위치용)", "미금베이커리", "2026-12-19"
NOW = "2026-12-17T10:00:00+09:00"
POLICY = {"safety_stock_pct": 10, "max_waste_pct": 4}


@pytest.fixture(autouse=True)
def _brunch_data(monkeypatch):
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(DEMO_DIR))


def _rec(day=DAY, now=NOW):
    return T.recommend_order.invoke({"target_date": day, "now": now, **POLICY})


def _bread(rec):
    return next(x for x in rec["lines"] if x["item"] == BREAD)["recommended_qty"]


def _place(qty, order_id="PO1217-B1"):
    return T.check_order_mistakes.invoke(
        {
            "order_id": order_id,
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": qty, "unit": "20매 봉"}],
            "delivery_date": DAY,
            "ordered_at": "2026-12-17T11:00:00+09:00",
            **POLICY,
        }
    )


def _draft(qty):
    T.submit_order_draft.invoke(
        {
            "supplier": BAKERY,
            "delivery_date": DAY,
            "items": [{"item": BREAD, "qty": qty, "unit": "20매 봉"}],
        }
    )


# ---- ① 오래된 재고 -----------------------------------------------------------------


def test_stale_stock_is_warned_on_recommendation():
    """재고 기록(12/16)이 13일 지난 상태로 12/30 납품분을 추천하면 경고가 붙는다."""
    rec = _rec("2026-12-30", "2026-12-29T15:00:00+09:00")
    assert rec["status"] == "ok"
    assert "13일 전" in rec["stock_warning"] and "12/16" in rec["stock_warning"]


def test_recent_stock_has_no_warning():
    assert "stock_warning" not in _rec()  # 12/16 재고, 12/17 실행: 1일


def test_stale_stock_is_warned_on_order_check():
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO1229-B1",
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": 5, "unit": "20매 봉"}],
            "delivery_date": "2026-12-30",
            "ordered_at": "2026-12-29T11:00:00+09:00",
            **POLICY,
        }
    )
    assert "13일 전" in out["stock_warning"]


# ---- ② 결근으로 줄인 발주서를 평소 수량이 덮음 ---------------------------------------------


def test_usual_order_over_reduced_draft_asks_to_confirm():
    usual = _bread(_rec())
    T.record_usage_adjustment(f"store_twin|E01|{DAY}", DAY, {BREAD: 3.0}, "직원 결근으로 일손 부족")
    reduced = _bread(_rec())
    assert reduced < usual
    _draft(reduced)

    out = _place(usual)
    hit = [i for i in out["issues"] if i["type"] == "draft_reduced_overridden"]
    assert len(hit) == 1 and hit[0]["action"] == "확인 필요"
    assert "직원 결근" in hit[0]["message"] and "12/19" in hit[0]["message"]
    assert hit[0]["draft_qty"] == reduced
    assert out["status"] == "확인 필요"


def test_plain_draft_replaced_by_bigger_order_is_not_flagged():
    """줄인 이유(소진 보정)가 없는 발주서면 이 안내를 하지 않는다."""
    _draft(3)
    out = _place(8)
    assert not [i for i in out["issues"] if i["type"] == "draft_reduced_overridden"]


def test_order_matching_reduced_draft_is_not_flagged():
    T.record_usage_adjustment(f"store_twin|E01|{DAY}", DAY, {BREAD: 3.0}, "직원 결근으로 일손 부족")
    reduced = _bread(_rec())
    _draft(reduced)
    out = _place(reduced)
    assert not [i for i in out["issues"] if i["type"] == "draft_reduced_overridden"]


# ---- ③ 장부 초기화 -----------------------------------------------------------------


def test_reset_clears_ledger_and_adjustments():
    before = _bread(_rec())
    T.record_usage_adjustment("calendar|cal-1", DAY, {BREAD: -2.0}, "플리마켓")
    _draft(4)
    assert _bread(_rec()) != before  # 일정·발주서가 추천을 바꿈

    cleared = T.reset_order_ledger()
    assert cleared == {"ledger": 1, "usage_adjustments": 1}
    assert not T.ledger_path().exists() and not T.usage_adjustments_path().exists()
    assert _bread(_rec()) == before  # 처음 판과 같은 추천


def test_reset_command(capsys):
    from restaurant_agent.features.sales_ordering.__main__ import main

    _draft(4)
    assert main(["reset"]) == 0
    assert "발주 장부 1건" in capsys.readouterr().out
    assert main([]) == 2


# ---- 비서가 고친 발주서 · 문구 · 다른 날 발주서 ----------------------------------------------


def _correct_draft(draft_qty, new_qty):
    d = T.submit_order_draft.invoke(
        {
            "supplier": BAKERY,
            "delivery_date": DAY,
            "items": [{"item": BREAD, "qty": draft_qty, "unit": "20매 봉"}],
        }
    )
    out = T.request_order_correction.invoke(
        {
            "order_id": d["order_id"],
            "supplier": BAKERY,
            "original_items": [{"item": BREAD, "qty": draft_qty, "unit": "20매 봉"}],
            "proposed_items": [{"item": BREAD, "qty": new_qty, "unit": "20매 봉"}],
            "reasons": ["결근"],
            "original_delivery_date": DAY,
        }
    )
    assert out["status"] == "corrected"
    return d["order_id"]


def test_actual_order_replaces_corrected_draft():
    """발주서 8봉 → 결근으로 수정 발주 5봉 → 사장님이 실제로 8봉: 중복이 아니고, 장부엔 실제 발주만."""
    T.record_usage_adjustment(f"store_twin|E01|{DAY}", DAY, {BREAD: 3.0}, "직원 결근으로 일손 부족")
    draft_id = _correct_draft(8, 5)

    out = _place(8)
    kinds = {i["type"] for i in out["issues"]}
    assert "duplicate_delivery" not in kinds
    assert out["replaced_draft"] == [BREAD]
    assert "draft_reduced_overridden" in kinds  # 수정 발주(5봉)보다 많이 넣음
    ids = {o["order_id"] for o in T.existing_orders(BAKERY, T._d(DAY))}
    assert ids == {"PO1217-B1"} and draft_id not in ids


def test_small_adjustment_does_not_claim_the_draft_was_reduced_for_it():
    """사장님이 낮게 잡은 발주서(3봉) 뒤에 작은 결근 보정(0.2봉): 결근 때문에 줄였다고 하지 않는다."""
    _draft(3)
    T.record_usage_adjustment(f"store_twin|E09|{DAY}", DAY, {BREAD: 0.2}, "직원 결근으로 일손 부족")
    out = _place(8)
    assert not [i for i in out["issues"] if i["type"] == "draft_reduced_overridden"]


def test_reduced_message_does_not_assert_cause():
    T.record_usage_adjustment(f"store_twin|E01|{DAY}", DAY, {BREAD: 3.0}, "직원 결근으로 일손 부족")
    _draft(_bread(_rec()))
    msg = next(i for i in _place(8)["issues"] if i["type"] == "draft_reduced_overridden")["message"]
    assert (
        "때문에" not in msg
        and "줄인 수량일 수 있습니다" in msg
        and "(12/19(토) 직원 결근으로 일손 부족)" in msg
    )


def test_draft_left_on_another_day_is_noted():
    _draft(8)  # 12/19 발주서
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO1217-B2",
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": 8, "unit": "20매 봉"}],
            "delivery_date": "2026-12-20",
            "ordered_at": "2026-12-17T16:00:00+09:00",
            **POLICY,
        }
    )
    hit = [i for i in out["issues"] if i["type"] == "draft_other_day"]
    assert len(hit) == 1 and hit[0]["action"] == "참고" and "12/19" in hit[0]["message"]


def test_same_day_draft_is_not_noted_as_other_day():
    _draft(8)
    out = _place(8)
    assert not [i for i in out["issues"] if i["type"] == "draft_other_day"]


@pytest.mark.parametrize(("ordered_day", "noted"), [("2026-12-19", True), ("2026-12-20", False)])
def test_delivered_draft_is_not_noted_as_left(ordered_day, noted):
    """12/19 납품 발주서: 납품 당일까지는 알리고, 납품일이 지나면 이미 받은 것이라 알리지 않는다."""
    _draft(8)
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO1220-B3",
            "supplier": BAKERY,
            "items": [{"item": BREAD, "qty": 8, "unit": "20매 봉"}],
            "delivery_date": "2026-12-22",
            "ordered_at": f"{ordered_day}T16:00:00+09:00",
            **POLICY,
        }
    )
    assert any(i["type"] == "draft_other_day" for i in out["issues"]) is noted
