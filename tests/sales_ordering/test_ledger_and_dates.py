"""282 실행 기록에서 나온 버그 회귀 테스트 (발주 장부, 발주번호, 납품일, 누락 기준, 문장).

데이터: 282브런치 12/16 마감 스냅샷(demo_1216). 이벤트는 실제 재생 파일에서 그대로 읽는다.
"""

import json
from pathlib import Path

import pytest

from restaurant_agent.features.sales_ordering import tools as T
from restaurant_agent.features.sales_ordering.notify import (
    correction_notification,
    draft_notification,
)

ROOT = Path(__file__).resolve().parents[2]
BRUNCH = ROOT / "data" / "examples" / "282brunch"
DEMO_DIR = BRUNCH / "agent" / "sales_ordering" / "demo_1216"
WEEK = BRUNCH / "agent" / "sales_ordering" / "events.jsonl"
EVAL = BRUNCH / "eval" / "sales" / "events.jsonl"


@pytest.fixture(autouse=True)
def _brunch_data(monkeypatch):
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(DEMO_DIR))


def _event(path: Path, event_id: str) -> dict:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            e = json.loads(line)
            if e["id"] == event_id:
                return e
    raise KeyError(event_id)


def _check(path: Path, event_id: str, **over) -> dict:
    e = _event(path, event_id)
    p = e["payload"]
    args = {
        "order_id": p["order_id"],
        "supplier": p["supplier"],
        "items": p["items"],
        "delivery_date": p.get("delivery_date"),
        "safety_stock_pct": 10,
        "max_waste_pct": 4,
        "ordered_at": e["occurred_at"],
        "correction_of": p.get("correction_of"),
        **over,
    }
    return T.check_order_mistakes.invoke(args)


def _types(out: dict) -> dict:
    return {i["type"]: i for i in out["issues"]}


# ---- 발주번호·날짜 -----------------------------------------------------------------


def test_order_already_in_system_is_not_a_duplicate():
    """C1: 입력 직후 확인하는 발주가 이미 orders.csv 에 있어도 '이미 등록된 번호'가 아니다."""
    out = _check(WEEK, "so282-C1")
    found = _types(out)
    assert "duplicate_order_id" not in found and "past_delivery" not in found
    assert found["stale_stock"]["action"] == "참고"
    assert out["proposed_items"] is None


def test_same_order_id_with_different_content_is_flagged():
    e = _event(WEEK, "so282-C1")
    items = [{**e["payload"]["items"][0], "qty": 9}]
    out = _check(WEEK, "so282-C1", items=items)
    issue = _types(out)["duplicate_order_id"]
    assert issue["action"] == "확인 필요" and "다른 품목·수량" in issue["message"]


def test_correction_of_same_number_is_quiet():
    """xo-05: 같은 발주번호의 정정(correction_of)은 경고하지 않는다."""
    _check(EVAL, "xo-04")
    out = _check(EVAL, "xo-05")
    assert "duplicate_order_id" not in _types(out)


def test_store_closed_day_proposes_next_open_delivery():
    """M5: 월요일(정기 휴무) 납품 → 12/22(화)로 바꾸는 수정안."""
    out = _check(WEEK, "so282-M5")
    issue = _types(out)["store_closed"]
    assert issue["action"] == "수정 요청" and "12/22(화)" in issue["message"]
    assert out["delivery_date"] == "2026-12-21"
    assert out["proposed_delivery_date"] == "2026-12-22"
    assert out["proposed_items"]


def test_supplier_non_delivery_day_proposes_next_delivery_day():
    """xo-03: 수·토 배송 거래처에 목요일 납품 → 12/26(토)."""
    out = _check(EVAL, "xo-03")
    issue = _types(out)["not_delivery_day"]
    assert "수·토요일에만" in issue["message"]
    assert out["proposed_delivery_date"] == "2026-12-26"


# ---- 발주 장부 -------------------------------------------------------------------


def test_checked_order_is_remembered_for_duplicate_delivery():
    """M3: 3분 전에 들어간 같은 거래처·같은 납품일 발주(M3-a)를 잡는다."""
    _check(WEEK, "so282-M3-a")
    out = _check(WEEK, "so282-M3")
    dup = [i for i in out["issues"] if i["type"] == "duplicate_delivery"]
    assert dup and all("PO1218-0682" in i["message"] for i in dup)
    assert "12/19(토)" in dup[0]["message"]


def test_approved_draft_counts_as_already_ordered():
    before = T.recommend_order.invoke({"target_date": "2026-12-19", "max_waste_pct": 4})
    line = next(x for x in before["lines"] if x["item"] == "로메인·어린잎 믹스")
    assert line["recommended_qty"] > 0
    T.submit_order_draft.invoke(
        {
            "supplier": "성남청과",
            "items": [{"item": line["item"], "qty": line["recommended_qty"], "unit": line["unit"]}],
            "delivery_date": "2026-12-19",
        }
    )
    after = T.recommend_order.invoke({"target_date": "2026-12-19", "max_waste_pct": 4})
    again = next(x for x in after["lines"] if x["item"] == "로메인·어린잎 믹스")
    assert again["recommended_qty"] == 0  # 이미 넣은 발주서만큼 재고로 친다
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO-NEW",
            "supplier": "성남청과",
            "items": [{"item": "로메인·어린잎 믹스", "qty": 1, "unit": line["unit"]}],
            "delivery_date": "2026-12-19",
            "ordered_at": "2026-12-18T16:00:00",
        }
    )
    # 실제로 넣은 발주가 그 발주서를 대신한다: 중복이 아니다
    assert out["replaced_draft"] == ["로메인·어린잎 믹스"]
    assert "duplicate_delivery" not in _types(out)
    # 두 번째 실제 발주는 여전히 중복
    again = T.check_order_mistakes.invoke(
        {
            "order_id": "PO-NEW2",
            "supplier": "성남청과",
            "items": [{"item": "로메인·어린잎 믹스", "qty": 1, "unit": line["unit"]}],
            "delivery_date": "2026-12-19",
            "ordered_at": "2026-12-18T16:10:00",
        }
    )
    assert "PO-NEW" in _types(again)["duplicate_delivery"]["message"]
    assert "replaced_draft" not in again


def test_actual_order_missing_a_draft_item_is_flagged():
    T.submit_order_draft.invoke(
        {
            "supplier": "성남청과",
            "items": [
                {"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"},
                {"item": "애플민트", "qty": 1, "unit": "100g 팩"},
            ],
            "delivery_date": "2026-12-19",
        }
    )
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO-NEW",
            "supplier": "성남청과",
            "items": [{"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"}],
            "delivery_date": "2026-12-19",
            "ordered_at": "2026-12-18T16:00:00",
        }
    )
    issue = _types(out)["draft_item_missing"]
    assert issue["action"] == "확인 필요"
    assert issue["message"] == "승인한 발주서에 있던 애플민트 1팩(100g)이 이번 발주에 없습니다."
    # 이 발주가 대신한 발주서의 품목
    assert out["replaced_draft"] == ["로메인·어린잎 믹스", "애플민트"]


def test_correction_replaces_the_original_order():
    _check(WEEK, "so282-M1")  # 계란 160판
    T.request_order_correction.invoke(
        {
            "order_id": "PO1217-0680",
            "supplier": "이천계란농장",
            "original_items": [{"item": "계란(특란)", "qty": 160, "unit": "30구 판"}],
            "proposed_items": [{"item": "계란(특란)", "qty": 11, "unit": "30구 판"}],
            "reasons": ["0을 하나 더 입력"],
            "delivery_date": "2026-12-19",
        }
    )
    rows = [o for o in T._orders() if o["order_id"] == "PO1217-0680"]
    assert [(o["item"], o["qty"]) for o in rows] == [("계란(특란)", 11)]


def test_reset_clears_the_ledger():
    _check(WEEK, "so282-M3-a")
    T.reset_order_ledger()
    out = _check(WEEK, "so282-M3")
    assert "duplicate_delivery" not in _types(out)


# ---- 판단 기준 -------------------------------------------------------------------


def test_usual_item_missing_when_needed_even_below_80_percent():
    """M2: 로메인은 성남청과 발주의 76%지만, 이번 납품분에 필요해서 누락으로 본다."""
    out = _check(WEEK, "so282-M2")
    issue = _types(out)["usual_item_missing"]
    assert issue["item"] == "로메인·어린잎 믹스" and issue["action"] == "수정 요청"


def test_extra_order_for_same_day_is_not_missing_items():
    """xo-07: 같은 날 같은 거래처 발주(xo-01)가 따로 있으면 추가분이라 누락을 따지지 않는다."""
    _check(EVAL, "xo-01")
    out = _check(EVAL, "xo-07")
    assert "usual_item_missing" not in _types(out)
    assert out["proposed_items"] is None


def test_small_waste_is_reference_not_request():
    """C3: 한 포장도 안 되는 몇천 원어치 폐기로 승인을 요청하지 않는다."""
    out = _check(WEEK, "so282-C3")
    assert out["proposed_items"] is None
    assert all(i["action"] == "참고" for i in out["issues"])


def test_price_digit_typo_needs_check():
    out = _check(WEEK, "so282-M4")
    issue = _types(out)["price_typo"]
    assert issue["action"] == "확인 필요" and "10.0배" in issue["message"]


def test_wrong_supplier_needs_check():
    out = _check(WEEK, "so282-M7")
    assert _types(out)["supplier_mismatch"]["action"] == "확인 필요"


def test_below_min_order_mentioned_when_supplier_usually_meets_it():
    out = _check(EVAL, "xo-09")
    issue = _types(out)["below_min_order"]
    assert "39,500원" in issue["message"] and "배송비" in issue["message"]


# ---- 문장 ------------------------------------------------------------------------


def test_correction_alert_shows_date_change_and_units():
    note = correction_notification(
        {
            "order_id": "PO1220-0688",
            "supplier": "분당종합식자재",
            "original_items": [{"item": "쪽파", "qty": 1, "unit": "500g 단"}],
            "proposed_items": [],
            "reasons": ["폐기"],
            "delivery_date": "2026-12-22",
            "original_delivery_date": "2026-12-21",
        }
    )
    assert "납품 12/21→12/22" in note.headline()
    assert "납품일: 12/21(월) → 12/22(화)" in note.detail
    assert "쪽파: 1단(500g) → 빼기" in note.detail


def test_owner_note_stays_out_of_the_supplier_file(tmp_path):
    args = {
        "supplier": "성남청과",
        "items": [
            {"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"},
            {"item": "애플민트", "qty": 1, "unit": "100g 팩"},
        ],
        "delivery_date": "2026-12-17",
        "note_to_owner": "최소 주문액에 32,000원 모자랍니다",
    }
    note = draft_notification(args)
    assert "로메인·어린잎 믹스 외 1품목" in note.headline() and "납품 12/17" in note.headline()
    assert "참고: 최소 주문액" in note.detail and "12/17(목)" in note.detail
    out = T.submit_order_draft.invoke(args)
    doc = Path(out["file"]).read_text(encoding="utf-8")
    assert "최소 주문액" not in doc
    assert "| 로메인·어린잎 믹스 | 1박스(1kg) |" in doc and "12/17(목)" in doc


def test_shortage_message_is_one_sentence():
    out = _check(EVAL, "xo-09")
    msg = _types(out)["order_too_small"]["message"]
    assert "부족해 12/26(토) 영업 중 품절이 예상됩니다." in msg and "부족합니다," not in msg


def test_typo_hint_and_correction_both_named():
    """계란 160판: '16판을 넣으려다' 안내와 수정안(추천 수량)이 다르면 둘 다 밝힌다."""
    out = _check(WEEK, "so282-M1")
    outlier = _types(out)["qty_outlier"]
    fixed = next(p["qty"] for p in out["proposed_items"] if p["item"] == "계란(특란)")
    assert outlier["typo_qty"] == 16 and fixed != 16
    assert "16판(30구)을 넣으려다" in outlier["message"]
    assert f"수정안은 매출로 계산한 추천 {fixed}판(30구)이고" in outlier["message"]
    assert "원래 16판(30구)을 넣으려던 거라면 그 수량으로 고쳐도 됩니다." in outlier["message"]


def test_ordering_the_recommendation_is_not_called_excess():
    """추천대로 넣은 애플민트 1팩: 포장 단위 탓 폐기는 참고로만, '과다'로 몰지 않는다."""
    rec = T.recommend_order.invoke(
        {"target_date": "2026-12-17", "max_waste_pct": 4, "safety_stock_pct": 10}
    )
    items = rec["by_supplier"]["성남청과"]["items"]
    assert any(i["item"] == "애플민트" for i in items)
    out = T.find_order_mistakes("T-1", "성남청과", items, T._d("2026-12-17"), 10, 4)
    mint = [i for i in out["issues"] if i["item"] == "애플민트"]
    assert mint and all(i["action"] == "참고" and i.get("within_recommendation") for i in mint)


# ---- 키 없이 돌려 찾은 입력 실수들 -----------------------------------------------


def _find(items, **kw):
    args = {
        "order_id": "PO-T",
        "supplier": "성남청과",
        "items": items,
        "delivery_date": T._d("2026-12-18"),
        "safety_stock_pct": 10,
        "max_waste_pct": 4,
        "ordered_at": T._dt("2026-12-17T10:00:00"),
    }
    args.update(kw)
    return T.find_order_mistakes(**args)


LETTUCE = {"item": "양상추", "qty": 1, "unit": "4kg 박스(8통)"}


def test_empty_order_is_flagged_without_proposal():
    out = _find([])
    assert _types(out)["empty_order"]["action"] == "확인 필요"
    assert out["proposed_items"] is None
    assert "usual_item_missing" not in _types(out)  # 모든 품목이 빠졌다고 하지 않는다


def test_missing_supplier_and_order_id_are_flagged():
    out = _find(
        [{"item": "양파", "qty": 1, "unit": "3kg 망"}], supplier="", order_id="", delivery_date=None
    )
    types = _types(out)
    assert {"missing_supplier", "missing_order_id"} <= set(types)
    assert "supplier_mismatch" not in types  # 거래처가 비었는데 '평소 거래처' 를 따지지 않는다
    assert "past_delivery" not in types  # 짐작한 납품일로 날짜가 지났다고 하지 않는다
    assert out["delivery_date_assumed"] is True


def test_bad_quantities_do_not_produce_an_unusable_proposal():
    out = _find(
        [
            {"item": "양파", "qty": "두 망", "unit": "3kg 망"},
            {"item": "대파", "qty": -1, "unit": "1kg 단"},
        ]
    )
    assert out["proposed_items"] is None
    assert {"invalid_qty"} <= set(_types(out))


def test_partial_item_name_is_matched_to_the_registered_item():
    out = _find([{"item": "로메인", "qty": 1, "unit": "1kg 박스"}, LETTUCE])
    assert _types(out)["unknown_item"]["suggestion"] == "로메인·어린잎 믹스"
    names = [p["item"] for p in out["proposed_items"]]
    assert names.count("로메인·어린잎 믹스") == 1 and "로메인" not in names


@pytest.mark.parametrize(
    ("given", "master"),
    [("4kg·8통 박스", "4kg 박스(8통)"), ("개", "1개"), ("박스(4kg·8통)", "4kg 박스(8통)")],
)
def test_same_unit_written_differently(given, master):
    assert T.same_unit(given, master)


def test_different_unit_still_flagged():
    assert not T.same_unit("kg", "4kg 박스(8통)")
    out = _find([{"item": "양상추", "qty": 4, "unit": "kg"}])
    assert "unit_mismatch" in _types(out)


@pytest.mark.parametrize(
    ("text", "iso"),
    [
        ("12월 18일", "2026-12-18"),
        ("12/18", "2026-12-18"),
        ("2026년 12월 18일", "2026-12-18"),
        ("12/18(금)", "2026-12-18"),
    ],
)
def test_human_dates_are_read(text, iso):
    assert T._d(text).isoformat() == iso


def test_unknown_correction_target_and_far_delivery_are_flagged():
    out = _find([LETTUCE], correction_of="PO-NOPE")
    assert "correction_target_missing" in _types(out)
    far = _find([LETTUCE], delivery_date=T._d("2027-01-20"))
    assert "34일 뒤" in _types(far)["far_delivery"]["message"]


def test_reentering_an_order_after_its_correction_says_so():
    T.record_order("PO-T", "성남청과", "2026-12-18", [LETTUCE], "placed")
    T.record_order("PO-T", "성남청과", "2026-12-18", [{**LETTUCE, "qty": 2}], "correction")
    out = _find([LETTUCE])
    assert "이미 수정 발주로 고쳐 두었습니다" in _types(out)["duplicate_order_id"]["message"]


def test_late_note_uses_readable_deadline():
    rec = T.recommend_order.invoke(
        {"target_date": "2026-12-18", "now": "2026-12-17T21:00:00", "max_waste_pct": 4}
    )
    late = rec["by_supplier"]["치즈앤델리"]["late"]["message"]
    assert "주문 마감(12/17(목) 15:00)" in late and "2026-12-17" not in late


def test_usage_adjustment_lowers_daily_close_recommendation():
    """다른 기능이 '그날 덜 쓴다'고 기록하면 매출 마감 추천이 그만큼 줄인다 (예: 직원 결근)."""
    args = {"target_date": "2026-12-19", "max_waste_pct": 4, "safety_stock_pct": 10}

    def bread(out):
        return next(x for x in out["lines"] if x["item"] == "우유식빵(샌드위치용)")

    usual = bread(T.recommend_order.invoke(args))
    assert usual["recommended_qty"] >= 2
    less = float(usual["forecast_usage"]) / 2
    T.record_usage_adjustment(
        "absence|E01|2026-12-19",
        "2026-12-19",
        {"우유식빵(샌드위치용)": less},
        "직원 결근으로 일손 부족",
    )
    cut = bread(T.recommend_order.invoke(args))
    assert cut["recommended_qty"] < usual["recommended_qty"]
    assert any(n.startswith("12/19(토) 직원 결근으로 일손 부족 → 덜 쓸 양") for n in cut["notes"])

    # 같은 key 로 다시 기록해도 두 번 빼지 않는다
    T.record_usage_adjustment(
        "absence|E01|2026-12-19",
        "2026-12-19",
        {"우유식빵(샌드위치용)": less},
        "직원 결근으로 일손 부족",
    )
    assert bread(T.recommend_order.invoke(args))["recommended_qty"] == cut["recommended_qty"]

    # 납품 전날 덜 쓰면 납품일 재고가 는다 (12/18 기록 → 12/19 납품분)
    T.record_usage_adjustment("other", "2026-12-18", {"우유식빵(샌드위치용)": 1}, "단체 예약 취소")
    assert float(bread(T.recommend_order.invoke(args))["stock_at_delivery"]) > float(
        cut["stock_at_delivery"]
    )

    # 기준 추천(매장 트윈·백테스트용)은 보정 없이 그대로
    base = bread(T.build_recommendation(T._d("2026-12-19"), 0.0, 10, 4))
    assert base["recommended_qty"] == usual["recommended_qty"]

    # 빈 보정으로 취소, 장부 초기화로 모두 비움
    T.record_usage_adjustment("other", "2026-12-18", {}, "")
    T.reset_order_ledger()
    assert bread(T.recommend_order.invoke(args))["recommended_qty"] == usual["recommended_qty"]


def test_usage_adjustment_cannot_create_stock_out_of_thin_air():
    """덜 쓰는 양은 그날 쓸 양까지만 친다 (100봉을 덜 쓴다고 해도 그날 쓸 양만큼만 재고가 남는다)."""
    item, day = "우유식빵(샌드위치용)", T._d("2026-12-17")

    def stock_at_delivery():
        out = T.recommend_order.invoke({"target_date": "2026-12-19", "max_waste_pct": 4})
        return next(x for x in out["lines"] if x["item"] == item)["stock_at_delivery"]

    T.record_usage_adjustment("k", day, {item: 100}, "단체 예약 취소")
    big = stock_at_delivery()
    T.record_usage_adjustment("k", day, {item: T._day_need(item, day, T._daily_usage())["qty"]}, "")
    assert big == stock_at_delivery()


def test_existing_orders_lists_live_orders_for_supplier_and_day():
    """다른 기능이 고칠 발주를 찾을 때: 그 거래처·납품일의 살아 있는 발주만 (대신 처리된 발주서 제외)."""
    bread = {"item": "우유식빵(샌드위치용)", "qty": 8, "unit": "20매 봉"}
    T.submit_order_draft.invoke(
        {"supplier": "미금베이커리", "items": [bread], "delivery_date": "2026-12-19"}
    )
    found = T.existing_orders("미금베이커리", "2026-12-19")
    assert [o["source"] for o in found] == ["draft"]
    assert found[0]["items"] == [bread]
    assert T.existing_orders("미금베이커리", "2026-12-20") == []
    T.check_order_mistakes.invoke(
        {
            "order_id": "PO-REAL",
            "supplier": "미금베이커리",
            "items": [{**bread, "qty": 7}],
            "delivery_date": "2026-12-19",
        }
    )
    found = T.existing_orders("미금베이커리", "2026-12-19")
    assert [o["order_id"] for o in found] == ["PO-REAL"]  # 실제 발주가 발주서를 대신


def test_plan_usage_change_matches_daily_close_and_previews_without_writing():
    """다른 기능이 '그날 덜 쓴다'를 넘기면 기능 1 이 줄일 발주를 정한다 — 마감 추천과 같은 계산."""
    from datetime import datetime

    now = datetime(2026, 12, 18, 15, 10)
    pol = {"max_waste_pct": 4, "safety_stock_pct": 5}
    less = {"우유식빵(샌드위치용)": 1.15, "케첩": 0.3}
    plan = T.plan_usage_change("k1", "2026-12-19", less, "직원 결근", now, 5, 4)
    assert not T.usage_adjustments_path().exists()  # 미리보기는 기록하지 않는다
    bread = next(x for x in plan["lines"] if x["item"] == "우유식빵(샌드위치용)")
    assert bread["delivery_date"] == "2026-12-19" and bread["new_qty"] < bread["base_qty"]

    # 적용: 발주서 + 같은 key 로 보정 기록 → 마감 추천이 줄인 품목을 다시 채우지 않는다
    for g in plan["by_supplier"]:
        T.submit_order_draft.invoke(
            {
                "supplier": g["supplier"],
                "items": g["order_items"],
                "delivery_date": g["delivery_date"],
            }
        )
    T.record_usage_adjustment("k1", "2026-12-19", less, "직원 결근")
    rec = T.recommend_order.invoke({"target_date": "2026-12-19", **pol})
    for x in plan["changed"]:
        assert next(r for r in rec["lines"] if r["item"] == x["item"])["recommended_qty"] == 0

    # 같은 key 로 다시 미리 봐도 두 번 빼지 않는다 (이미 넣은 발주서가 기준, 더 줄일 것 없음)
    again = T.plan_usage_change("k1", "2026-12-19", less, "직원 결근", now, 5, 4)
    assert again["changed"] == []


def test_plan_usage_change_corrects_an_order_already_placed():
    from datetime import datetime

    T.submit_order_draft.invoke(
        {
            "supplier": "미금베이커리",
            "items": [{"item": "우유식빵(샌드위치용)", "qty": 8, "unit": "20매 봉"}],
            "delivery_date": "2026-12-19",
        }
    )
    plan = T.plan_usage_change(
        "k2",
        "2026-12-19",
        {"우유식빵(샌드위치용)": 1.15},
        "직원 결근",
        datetime(2026, 12, 18, 15, 10),
        5,
        4,
    )
    g = next(g for g in plan["by_supplier"] if g["supplier"] == "미금베이커리")
    assert g["correction_of"] and g["original_items"][0]["qty"] == 8
    assert 0 < g["order_items"][0]["qty"] < 8


# ---- 장부 안전성: 실패한 도구가 장부를 망가뜨리지 않게 ---------------------------------------


def test_failed_correction_does_not_cancel_the_original_order():
    _check(WEEK, "so282-M1")  # 계란 160판이 장부에 들어간다
    out = T.request_order_correction.invoke(
        {
            "order_id": "PO1217-0680",
            "supplier": "이천계란농장",
            "original_items": [{"item": "계란(특란)", "qty": 160, "unit": "30구 판"}],
            "proposed_items": [{"item": "계란(특란)", "qty": 0, "unit": "30구 판"}],
            "reasons": ["잘못된 수정안"],
            "delivery_date": "2026-12-19",
        }
    )
    assert out["status"] == "error"
    rows = [o for o in T._orders() if o["order_id"] == "PO1217-0680"]
    assert [(o["item"], o["qty"]) for o in rows] == [("계란(특란)", 160)]


def test_correction_without_delivery_date_keeps_the_original_date():
    _check(WEEK, "so282-M1")
    original = next(o for o in T._orders() if o["order_id"] == "PO1217-0680")
    out = T.request_order_correction.invoke(
        {
            "order_id": "PO1217-0680",
            "supplier": "이천계란농장",
            "original_items": [{"item": "계란(특란)", "qty": 160, "unit": "30구 판"}],
            "proposed_items": [{"item": "계란(특란)", "qty": 11, "unit": "30구 판"}],
            "reasons": ["0을 하나 더 입력"],
        }
    )
    assert out["status"] == "corrected"
    assert out["delivery_date"] == original["delivery_date"].isoformat()
    rows = [o for o in T._orders() if o["order_id"] == "PO1217-0680"]
    assert [(o["item"], o["qty"]) for o in rows] == [("계란(특란)", 11)]


def test_failed_check_keeps_the_approved_draft():
    T.submit_order_draft.invoke(
        {
            "supplier": "성남청과",
            "items": [{"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"}],
            "delivery_date": "2026-12-19",
        }
    )
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO-NEW",
            "supplier": "성남청과",
            "items": [{"item": "로메인·어린잎 믹스", "qty": 1, "unit": "1kg 박스"}],
            "delivery_date": "2026-12-19",
            "safety_stock_pct": -50,  # 잘못된 값 → 검사 실패
        }
    )
    assert out["status"] == "error"
    drafts = [o for o in T._orders() if o.get("source") == "draft"]
    assert [o["item"] for o in drafts] == ["로메인·어린잎 믹스"]


def test_utc_time_is_read_as_korean_time():
    assert T._dt("2026-12-16T05:40:00Z").isoformat() == "2026-12-16T14:40:00"
    assert T._dt("2026-12-16T14:40:00+09:00").isoformat() == "2026-12-16T14:40:00"
    assert T._dt("2026-12-16T14:40:00").isoformat() == "2026-12-16T14:40:00"


def test_broken_recipe_row_is_skipped_with_warning(tmp_path, monkeypatch):
    import shutil

    for f in DEMO_DIR.iterdir():
        shutil.copy(f, tmp_path / f.name)
    with (tmp_path / "recipes.csv").open("a", encoding="utf-8") as fp:
        fp.write("아무메뉴,계란(특란),abc\n")
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))
    out = T.recommend_order.invoke({"target_date": "2026-12-18", "max_waste_pct": 4})
    assert out["status"] == "ok"
    assert any("recipes.csv" in w for w in out["data_warnings"])


def test_failed_check_rollback_keeps_ledger_write_from_another_run(monkeypatch):
    """발주 확인이 실패해 장부를 되돌리는 동안 다른 실행(웹의 다른 스레드)이 쓴 기록은 남는다."""
    import threading
    import time

    other = threading.Thread(
        target=T.record_order,
        args=(
            "DRAFT-OTHER",
            "미금베이커리",
            "2026-12-20",
            [{"item": "우유식빵(샌드위치용)", "qty": 3}],
            "draft",
        ),
    )

    def slow_failing_check(*args, **kwargs):
        other.start()  # 검사 도중 다른 실행이 승인 발주서를 장부에 쓴다
        time.sleep(0.2)
        return {"status": "error", "message": "검사 실패"}

    monkeypatch.setattr(T, "find_order_mistakes", slow_failing_check)
    out = T.check_order_mistakes.invoke(
        {
            "order_id": "PO-FAIL",
            "supplier": "미금베이커리",
            "items": [{"item": "우유식빵(샌드위치용)", "qty": 8, "unit": "20매 봉"}],
            "delivery_date": "2026-12-19",
        }
    )
    other.join(timeout=5)
    assert out["status"] == "error"
    assert "DRAFT-OTHER" in T._ledger_orders()


def test_drafts_made_at_the_same_instant_get_different_order_ids(monkeypatch):
    """모델이 발주서 도구를 동시에 불러 같은 시각이 찍혀도, 거래처마다 발주번호가 달라야 한다."""
    from datetime import datetime as real_datetime

    from restaurant_agent.features.sales_ordering import tools as T

    class Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 12, 18, 9, 46, 48, 938859)

    from restaurant_agent.features.sales_ordering import drafts

    monkeypatch.setattr(drafts, "datetime", Frozen)
    ids = [
        T.submit_order_draft.invoke(
            {
                "supplier": s,
                "delivery_date": "2026-12-19",
                "items": [{"item": "우유", "qty": 1, "unit": "1L 팩"}],
            }
        )["order_id"]
        for s in ("미금베이커리", "분당종합식자재", "성남청과")
    ]
    assert len(set(ids)) == 3
