"""기능 1 테스트: 모델 없이 도구 계산만 검증한다 (예제 데이터 기준)."""

import shutil
from datetime import date, datetime
from pathlib import Path

import pytest

from restaurant_agent.core.events import dedupe, load_events
from restaurant_agent.core.profile import OwnerProfile
from restaurant_agent.features.sales_ordering import FEATURE
from restaurant_agent.features.sales_ordering.prompts import build_system_prompt, ordering_policy
from restaurant_agent.features.sales_ordering.tools import (
    analyze_consumption,
    assess_supply_vs_sales,
    build_recommendation,
    find_order_mistakes,
    load_order_history,
    load_sales_history,
    request_order_correction,
    submit_order_draft,
)

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples"
DATA = EXAMPLES / "sales_ordering"
TARGET = date(2026, 12, 16)  # 예제 마감일(12-15) 다음날


@pytest.fixture
def profile():
    return OwnerProfile.load(EXAMPLES / "owner_profile_chicken.json")


def _line(rec, item):
    return next(r for r in rec["lines"] if r["item"] == item)


def test_feature_contract():
    assert FEATURE.name == "sales_ordering"
    assert set(FEATURE.approval_required) == {"submit_order_draft", "request_order_correction"}
    names = {t.name for t in FEATURE.tools}
    assert names >= {
        "recommend_order",
        "check_order_mistakes",
        "submit_order_draft",
        "request_order_correction",
    }


# ---- 읽기 도구 ----


def test_load_sales_history_matches_event_total():
    out = load_sales_history.invoke({"start_date": "2026-12-15", "end_date": "2026-12-15"})
    # events.jsonl 의 so-001 total_sales 와 같아야 한다
    assert out["days"][0]["total_sales"] == 1_840_000
    assert out["days"][0]["weekday"] == "화"


def test_load_sales_history_rejects_long_range():
    """입력 오류는 예외 대신 error 결과로 (예외면 에이전트 실행 전체가 멈춤)."""
    out = load_sales_history.invoke({"start_date": "2026-01-01", "end_date": "2026-12-31"})
    assert out["status"] == "error" and "62일" in out["message"]


def test_load_order_history():
    out = load_order_history.invoke({"start_date": "2026-12-14", "end_date": "2026-12-14"})
    assert {o["item"] for o in out["orders"]} == {"닭(10호)", "치킨무"}


def test_analyze_consumption_weekend_peak():
    out = analyze_consumption.invoke({"item": "닭(10호)"})
    stats = out["items"][0]
    assert stats["weekday_median"]["토"] > stats["weekday_median"]["월"]
    assert stats["on_hand"] == 8


# ---- 발주 추천 ----


def test_recommend_order_basic():
    rec = build_recommendation(TARGET, safety_stock_pct=5, max_waste_pct=5)
    chicken = _line(rec, "닭(10호)")
    # 수요일 중앙값 70.5 × 1.05 − 재고 8 → 67 (올림)
    assert chicken["recommended_qty"] == 67
    assert _line(rec, "치킨무")["recommended_qty"] % 10 == 0  # 포장 단위
    assert set(rec["by_supplier"]) == {"한빛축산", "상암주류"}


def test_demand_adjustment_increases_order():
    base = _line(build_recommendation(TARGET), "닭(10호)")["recommended_qty"]
    match_day = _line(build_recommendation(TARGET, demand_adjustment_pct=30), "닭(10호)")
    assert match_day["recommended_qty"] > base
    assert "+30%" in match_day["basis"]


def test_waste_cap_limits_perishable_buffer():
    rec = build_recommendation(TARGET, safety_stock_pct=20, max_waste_pct=5)
    assert _line(rec, "닭(10호)")["buffer_pct"] == 5  # 유통기한 2일 → 폐기 한도 적용
    assert _line(rec, "생맥주 케그(20L)")["buffer_pct"] == 30  # 30일 → 오래 가는 품목 여유분


def test_recommend_rejects_past_date():
    assert build_recommendation(date(2026, 12, 15))["status"] == "error"


def test_profile_changes_recommendation(profile):
    """개인화 평가: 위험 성향을 바꾸면 추천 수량이 달라진다."""
    cautious = ordering_policy(profile)
    bold = ordering_policy(
        profile.model_copy(
            update={"preferences": {**profile.preferences, "risk_tolerance": "공격적"}}
        )
    )
    assert cautious["safety_stock_pct"] < bold["safety_stock_pct"]
    item = "치킨무"  # 유통기한이 길어 폐기 한도 영향을 받지 않는 품목
    q1 = _line(build_recommendation(TARGET, **cautious), item)["recommended_qty"]
    q2 = _line(build_recommendation(TARGET, **bold), item)["recommended_qty"]
    assert q2 > q1


def test_prompt_contains_policy(profile):
    prompt = build_system_prompt(profile)
    assert "safety_stock_pct = 5" in prompt
    assert "max_waste_pct = 5" in prompt


# ---- 발주 실수 확인 ----


def _event_order():
    events = load_events(DATA / "events.jsonl")
    return next(e for e in events if e.type == "sales_ordering.order_placed").payload


def test_catches_unit_mistake_and_missing_item():
    order = _event_order()  # 닭 400마리, 치킨무 없음
    out = find_order_mistakes(order["order_id"], order["supplier"], order["items"])
    types = {i["type"] for i in out["issues"]}
    assert out["status"] == "확인 필요"
    assert "qty_outlier" in types
    assert "usual_item_missing" in types
    assert out["issues"][0]["severity"] == "high"


def test_normal_order_passes():
    items = [
        {"item": "닭(10호)", "qty": 68, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    out = find_order_mistakes("PO-20261215-01", "한빛축산", items)
    assert out["status"] == "문제 없음", out["issues"]


def test_existing_order_id_and_delivery_duplicate():
    items = [{"item": "닭(10호)", "qty": 72, "unit": "마리"}]
    out = find_order_mistakes("PO-20261214-01", "한빛축산", items)
    types = {i["type"] for i in out["issues"]}
    assert "duplicate_order_id" in types


def test_unit_and_price_mistakes():
    items = [
        {"item": "닭(10호)", "qty": 70, "unit": "kg", "unit_price": 9000},
        {"item": "치킨무", "qty": 70, "unit": "개"},
    ]
    types = {i["type"] for i in find_order_mistakes("PO-20261215-09", "한빛축산", items)["issues"]}
    assert {"unit_mismatch", "price_change"} <= types


def test_split_lines_are_summed():
    """같은 품목을 두 줄로 나눠 넣으면 합계(40+30=70)로 비교한다."""
    items = [
        {"item": "닭(10호)", "qty": 40, "unit": "마리"},
        {"item": "닭(10호)", "qty": 30, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    types = {i["type"] for i in find_order_mistakes("PO-20261215-01", "한빛축산", items)["issues"]}
    assert types == {"duplicate_line"}


def test_typo_item_suggests_and_is_not_reported_missing():
    items = [
        {"item": "닭10호", "qty": 67, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    issues = find_order_mistakes("PO-20261215-01", "한빛축산", items)["issues"]
    assert [i["type"] for i in issues] == ["unknown_item"]
    assert issues[0]["suggestion"] == "닭(10호)"


# ---- 매출 기반 과소/과다 발주 → 수정 요청 ----


def _by_type(out, kind):
    return next(i for i in out["issues"] if i["type"] == kind)


def test_too_large_order_predicts_waste_and_proposes_fix():
    """닭 400마리: 유통기한 2일 동안 다 못 씀 → 폐기 예상, 추천량 + 빠진 치킨무로 수정안."""
    order = _event_order()
    out = find_order_mistakes(
        order["order_id"], order["supplier"], order["items"], safety_stock_pct=5, max_waste_pct=5
    )
    issue = _by_type(out, "order_too_large")
    assert issue["severity"] == "high"
    assert issue["expected_waste"] > 200
    assert issue["suggested_qty"] == 67
    proposed = {i["item"]: i["qty"] for i in out["proposed_items"]}
    assert proposed == {"닭(10호)": 67, "치킨무": 50}


def test_too_small_order_predicts_stockout():
    items = [
        {"item": "닭(10호)", "qty": 30, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    out = find_order_mistakes(
        "PO-20261215-01", "한빛축산", items, safety_stock_pct=5, max_waste_pct=5
    )
    issue = _by_type(out, "order_too_small")
    assert issue["severity"] == "high"  # 38 < 70.5 × 0.8
    assert issue["stockout_date"] == "2026-12-16"
    assert {i["item"]: i["qty"] for i in out["proposed_items"]}["닭(10호)"] == 67
    assert "far_from_recommendation" not in {
        i["type"] for i in out["issues"]
    }  # 같은 내용 중복 안 함


def test_moderately_off_order_is_reference_only():
    """폐기·품절까지는 아니고 추천과만 크게 다르면 참고로만 알린다 (수정 요청 안 함)."""
    items = [
        {"item": "닭(10호)", "qty": 120, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    out = find_order_mistakes(
        "PO-20261215-01", "한빛축산", items, safety_stock_pct=5, max_waste_pct=5
    )
    issue = _by_type(out, "far_from_recommendation")
    assert issue["suggested_qty"] == 67 and issue["action"] == "참고"
    assert out["proposed_items"] is None
    assert out["status"] == "참고 사항"


def test_normal_order_has_no_proposal():
    items = [
        {"item": "닭(10호)", "qty": 68, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    out = find_order_mistakes("PO-20261215-01", "한빛축산", items)
    assert out["proposed_items"] is None and out["next_step"] is None


def test_assess_supply_ignores_order_being_checked(tmp_path, monkeypatch):
    """검사 중인 발주가 orders.csv 에 이미 있어도 재고로 이중 계산하지 않는다."""
    for f in DATA.glob("*.csv"):
        shutil.copy(f, tmp_path)
    with (tmp_path / "orders.csv").open("a", encoding="utf-8") as fp:
        fp.write("PO-20261215-01,2026-12-15,2026-12-16,한빛축산,닭(10호),30,마리,6500\n")
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))
    issue = assess_supply_vs_sales("닭(10호)", 30, TARGET, 5, exclude_order_id="PO-20261215-01")
    assert issue is not None and issue["kind"] == "order_too_small"
    assert issue["supply"] == 38


def test_request_order_correction_writes_corrected_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path))
    out = request_order_correction.invoke(
        {
            "order_id": "PO-20261215-01",
            "supplier": "한빛축산",
            "original_items": [{"item": "닭(10호)", "qty": 400, "unit": "마리"}],
            "proposed_items": [
                {"item": "닭(10호)", "qty": 67, "unit": "마리"},
                {"item": "치킨무", "qty": 50, "unit": "개"},
            ],
            "reasons": ["닭 400마리: 약 263마리 폐기 예상"],
            "delivery_date": "2026-12-16",
        }
    )
    assert out["status"] == "corrected" and out["sent"] is False
    assert {(c["item"], c["from"], c["to"]) for c in out["changes"]} == {
        ("닭(10호)", 400, 67),
        ("치킨무", 0, 50),
    }
    text = Path(out["file"]).read_text(encoding="utf-8")
    assert "수정 발주서" in text and "450,500" in text  # 67×6,500 + 50×300


def test_duplicate_event_is_skipped():
    """같은 order_id 이벤트가 두 번 와도 한 번만 처리된다 (core.dedupe)."""
    events = [e for e in load_events(DATA / "events.jsonl") if e.type.endswith("order_placed")]
    assert len(events) == 2
    assert len(list(dedupe(events))) == 1


# ---- 외부 영향 도구 ----


def test_submit_order_draft_writes_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path))
    out = submit_order_draft.invoke(
        {
            "supplier": "한빛축산",
            "items": [{"item": "닭(10호)", "qty": 67, "unit": "마리"}],
            "delivery_date": "2026-12-16",
        }
    )
    assert out["sent"] is False
    text = Path(out["file"]).read_text(encoding="utf-8")
    assert "435,500" in text  # 67 × 6,500


def test_custom_data_dir(tmp_path, monkeypatch):
    for f in DATA.glob("*.csv"):
        shutil.copy(f, tmp_path)
    (tmp_path / "inventory.csv").write_text(
        "as_of,item,on_hand,unit\n2026-12-15,닭(10호),100,마리\n", encoding="utf-8"
    )
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))
    rec = build_recommendation(TARGET)
    assert _line(rec, "닭(10호)")["recommended_qty"] == 0  # 재고 충분 → 발주 불필요


# ---- 회귀 테스트 (버그 수정) ----


def _copy_data(tmp_path, monkeypatch):
    for f in DATA.glob("*.csv"):
        shutil.copy(f, tmp_path)
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))
    return tmp_path


def test_excel_bom_csv_is_read(tmp_path, monkeypatch):
    d = _copy_data(tmp_path, monkeypatch)
    p = d / "sales.csv"
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
    assert build_recommendation(TARGET)["status"] == "ok"


def test_last_price_uses_date_order_not_file_order(tmp_path, monkeypatch):
    d = _copy_data(tmp_path, monkeypatch)
    p = d / "orders.csv"
    header, *rows = p.read_text(encoding="utf-8").splitlines()
    rows = [r for r in rows if "닭(10호)" not in r]
    rows += [  # 파일 순서는 최신이 먼저
        "PO-20261214-01,2026-12-14,2026-12-15,한빛축산,닭(10호),70,마리,9000",
        "PO-20261201-01,2026-12-01,2026-12-02,한빛축산,닭(10호),70,마리,6500",
    ]
    p.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    items = [
        {"item": "닭(10호)", "qty": 68, "unit": "마리", "unit_price": 9000},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    types = {i["type"] for i in find_order_mistakes("PO-20261215-01", "한빛축산", items)["issues"]}
    assert "price_change" not in types  # 직전(12-14) 단가 9000 과 같음


def test_incoming_order_is_consumed_before_delivery(tmp_path, monkeypatch):
    """12-16 에 들어온 70마리는 12-16 에 다 쓰므로 12-17 납품일 재고로 남지 않는다."""
    d = _copy_data(tmp_path, monkeypatch)
    (d / "inventory.csv").write_text(
        "as_of,item,on_hand,unit\n2026-12-15,닭(10호),0,마리\n", encoding="utf-8"
    )
    with (d / "orders.csv").open("a", encoding="utf-8") as fp:
        fp.write("PO-20261215-05,2026-12-15,2026-12-16,한빛축산,닭(10호),70,마리,6500\n")
    line = _line(build_recommendation(date(2026, 12, 17)), "닭(10호)")
    assert line["stock_at_delivery"] < 5
    assert line["recommended_qty"] > 60


def test_tool_input_errors_return_error_instead_of_raising():
    from restaurant_agent.features.sales_ordering.tools import recommend_order

    assert recommend_order.invoke({"target_date": "내일"})["status"] == "error"
    assert analyze_consumption.invoke({"days": 0})["status"] == "error"
    assert build_recommendation(TARGET, demand_adjustment_pct=-150)["status"] == "error"


def test_unreadable_qty_is_flagged_and_proposes_recommendation():
    items = [{"item": "닭(10호)", "qty": "사백", "unit": "마리"}, {"item": "치킨무", "qty": 50}]
    out = find_order_mistakes(
        "PO-20261215-01", "한빛축산", items, safety_stock_pct=5, max_waste_pct=5
    )
    assert out["issues"][0]["type"] == "invalid_qty"
    assert {i["item"]: i["qty"] for i in out["proposed_items"]}["닭(10호)"] == 67


def test_typo_item_is_still_checked_and_renamed_in_proposal():
    items = [
        {"item": "닭10호", "qty": 400, "unit": "마리"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    out = find_order_mistakes(
        "PO-20261215-01", "한빛축산", items, safety_stock_pct=5, max_waste_pct=5
    )
    types = {i["type"] for i in out["issues"]}
    assert {"unknown_item", "order_too_large"} <= types
    assert {i["item"]: i["qty"] for i in out["proposed_items"]}["닭(10호)"] == 67


def test_unit_mismatch_skips_quantity_comparisons():
    items = [
        {"item": "닭(10호)", "qty": 20, "unit": "kg"},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    types = {i["type"] for i in find_order_mistakes("PO-20261215-01", "한빛축산", items)["issues"]}
    assert types == {"unit_mismatch"}  # kg 수량을 마리와 비교해 엉뚱한 제안을 하지 않음


def test_blank_unit_price_is_not_a_price_change():
    items = [
        {"item": "닭(10호)", "qty": 68, "unit": "마리", "unit_price": ""},
        {"item": "치킨무", "qty": 50, "unit": "개"},
    ]
    assert find_order_mistakes("PO-20261215-01", "한빛축산", items)["status"] == "문제 없음"


def test_missing_item_not_flagged_when_stock_is_enough(tmp_path, monkeypatch):
    d = _copy_data(tmp_path, monkeypatch)
    (d / "inventory.csv").write_text(
        "as_of,item,on_hand,unit\n2026-12-15,닭(10호),8,마리\n2026-12-15,치킨무,500,개\n",
        encoding="utf-8",
    )
    items = [{"item": "닭(10호)", "qty": 68, "unit": "마리"}]
    assert find_order_mistakes("PO-20261215-01", "한빛축산", items)["status"] == "문제 없음"


def test_draft_warns_about_unknown_item(tmp_path, monkeypatch):
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path))
    out = submit_order_draft.invoke(
        {"supplier": "한빛축산", "items": [{"item": "닭10호", "qty": 5}]}
    )
    assert out["warnings"] and "등록되지 않은" in out["warnings"][0]


def test_profile_percent_strings_are_parsed(profile):
    p = profile.model_copy(
        update={"preferences": {"max_waste_pct": "5%", "safety_stock_pct": "12 %"}}
    )
    assert ordering_policy(p) == {"safety_stock_pct": 12.0, "max_waste_pct": 5.0}


def test_cache_refreshes_when_data_file_changes(tmp_path, monkeypatch):
    """CSV 캐시: 같은 폴더의 파일 내용이 바뀌면 새 값으로 계산한다."""
    d = _copy_data(tmp_path, monkeypatch)
    before = _line(build_recommendation(TARGET), "닭(10호)")["recommended_qty"]
    (d / "inventory.csv").write_text(
        "as_of,item,on_hand,unit\n2026-12-15,닭(10호),1000,마리\n", encoding="utf-8"
    )
    after = _line(build_recommendation(TARGET), "닭(10호)")["recommended_qty"]
    assert before > 0 and after == 0


# ---- 실제 매장 데이터(282 브런치)에서 나온 개선 ----


def _mini_store(
    tmp_path, monkeypatch, *, delivery_days="", pack=1, shelf=20, stock=0, loss=0, suppliers=None
):
    """월요일 휴무, 화~일 하루 10개 쓰는 품목 1개짜리 가게 (4주치 매출)."""
    sales = ["date,menu,qty,unit_price,amount"]
    d = date(2026, 11, 16)  # 월
    while d <= date(2026, 12, 13):  # 일
        if d.weekday() != 0:
            sales.append(f"{d},토스트,10,5000,50000")
        d = d.fromordinal(d.toordinal() + 1)
    (tmp_path / "sales.csv").write_text("\n".join(sales) + "\n", encoding="utf-8")
    (tmp_path / "recipes.csv").write_text(
        "menu,item,qty_per_menu\n토스트,식빵,1\n", encoding="utf-8"
    )
    (tmp_path / "items.csv").write_text(
        "item,unit,supplier,unit_price,shelf_life_days,order_cycle_days,pack_size,delivery_days,"
        "daily_loss\n"
        f'식빵,장,빵집,100,{shelf},1,{pack},"{delivery_days}",{loss}\n',
        encoding="utf-8",
    )
    if suppliers:
        (tmp_path / "suppliers.csv").write_text(
            "supplier,min_order,delivery_fee\n" + suppliers + "\n", encoding="utf-8"
        )
    (tmp_path / "orders.csv").write_text(
        "order_id,order_date,delivery_date,supplier,item,qty,unit,unit_price\n", encoding="utf-8"
    )
    (tmp_path / "inventory.csv").write_text(
        f"as_of,item,on_hand,unit\n2026-12-13,식빵,{stock},장\n", encoding="utf-8"
    )
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))


def test_closed_weekday_forecasts_zero(tmp_path, monkeypatch):
    _mini_store(tmp_path, monkeypatch)
    from restaurant_agent.features.sales_ordering.tools import _daily_usage, forecast_usage

    monday = forecast_usage(date(2026, 12, 14), _daily_usage())["식빵"]
    assert monday["qty"] == 0 and "휴무" in monday["basis"]


def test_delivery_days_set_cover_until_next_delivery(tmp_path, monkeypatch):
    """수·토 배송: 토요일 입고분은 토·일·(월 휴무)·화 를 버텨야 한다 → 4일, 사용 30개."""
    _mini_store(tmp_path, monkeypatch, delivery_days="수,토")
    line = _line(build_recommendation(date(2026, 12, 19), safety_stock_pct=0), "식빵")
    assert line["cover_days"] == 4
    assert line["forecast_usage"] == 30  # 월요일 휴무는 0


def test_no_recommendation_on_non_delivery_day(tmp_path, monkeypatch):
    _mini_store(tmp_path, monkeypatch, delivery_days="수,토")
    rec = build_recommendation(date(2026, 12, 15))  # 화요일
    line = _line(rec, "식빵")
    assert line["recommended_qty"] == 0 and "배송 없음" in line["basis"]
    assert rec["by_supplier"] == {}


def test_pack_size_overage_is_not_a_mistake(tmp_path, monkeypatch):
    """하루 10장 쓰는데 100장 묶음 한 봉: 줄일 수 없으니 수정 요청은 아니고,
    유통기한 안에 다 못 쓰는 건 '참고'로만 알린다. 두 봉이면 수정 요청."""
    _mini_store(tmp_path, monkeypatch, pack=100, shelf=4)
    one = find_order_mistakes(
        "PO-1", "빵집", [{"item": "식빵", "qty": 100, "unit": "장"}], date(2026, 12, 16), 5, 5
    )
    large = [i for i in one["issues"] if i["type"] == "order_too_large"]
    assert [i["action"] for i in large] == ["참고"] and large[0]["tradeoff"]
    assert "줄이라고는 못 합니다" in large[0]["message"]
    assert one["status"] == "참고 사항"
    two = find_order_mistakes(
        "PO-2", "빵집", [{"item": "식빵", "qty": 200, "unit": "장"}], date(2026, 12, 16), 5, 5
    )
    assert "order_too_large" in {i["type"] for i in two["issues"]}


def test_daily_loss_added_to_need(tmp_path, monkeypatch):
    """장부 외 손실 하루 2장: 화요일 필요량 10 → 12."""
    _mini_store(tmp_path, monkeypatch, loss=2)
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=0), "식빵")
    assert line["forecast_usage"] == 12 and line["recommended_qty"] == 12
    assert any("장부 외 손실" in n for n in line["notes"])


def test_daily_loss_not_applied_on_closed_day(tmp_path, monkeypatch):
    """휴무일(월)에는 매출이 없으니 손실도 더하지 않는다."""
    _mini_store(tmp_path, monkeypatch, loss=2)
    from restaurant_agent.features.sales_ordering.tools import _daily_usage, _day_need

    assert _day_need("식빵", date(2026, 12, 14), _daily_usage())["qty"] == 0


def test_below_min_order_flagged(tmp_path, monkeypatch):
    _mini_store(tmp_path, monkeypatch, suppliers="빵집,30000,3000")
    out = build_recommendation(date(2026, 12, 15), safety_stock_pct=0)
    note = out["by_supplier"]["빵집"]["below_min_order"]
    assert note["min_order"] == 30000 and note["short_by"] == 29000 and note["delivery_fee"] == 3000


def test_no_supplier_file_means_no_min_order(tmp_path, monkeypatch):
    _mini_store(tmp_path, monkeypatch)
    out = build_recommendation(date(2026, 12, 15), safety_stock_pct=0)
    assert "below_min_order" not in out["by_supplier"]["빵집"]


def test_actions_split_request_and_reference(tmp_path, monkeypatch):
    """폐기 예상(high)은 수정 요청, 재고 과다(medium)는 참고."""
    _mini_store(tmp_path, monkeypatch, shelf=3)
    waste = find_order_mistakes(
        "x1",
        "빵집",
        [{"item": "식빵", "qty": 60, "unit": "장"}],
        delivery_date=date(2026, 12, 15),
        safety_stock_pct=0,
        max_waste_pct=5,
    )
    issue = _by_type(waste, "order_too_large")
    assert issue["severity"] == "high" and issue["action"] == "수정 요청"
    assert waste["status"] == "확인 필요" and waste["proposed_items"] is not None

    _mini_store(tmp_path, monkeypatch, shelf=30)
    bulk = find_order_mistakes(
        "x2",
        "빵집",
        [{"item": "식빵", "qty": 100, "unit": "장"}],
        delivery_date=date(2026, 12, 15),
        safety_stock_pct=0,
    )
    issue = _by_type(bulk, "order_too_large")
    assert issue["severity"] == "medium" and issue["action"] == "참고"
    assert bulk["status"] == "참고 사항" and bulk["proposed_items"] is None


def test_variability_buffer_only_for_perishables(tmp_path, monkeypatch):
    """요일별 사용량이 들쭉날쭉하면 빨리 상하는 품목에만 여유분을 더 준다."""
    _mini_store(tmp_path, monkeypatch, shelf=4)
    sales = (tmp_path / "sales.csv").read_text(encoding="utf-8").splitlines()
    # 화요일 4주: 16, 10, 4, 10 → 중앙값 10, 변동 계수 ≈ 0.42 (최근 2주는 늘지 않음)
    tuesdays = {"2026-11-17": 16, "2026-11-24": 10, "2026-12-01": 4, "2026-12-08": 10}
    out = [sales[0]]
    for line in sales[1:]:
        d = line.split(",")[0]
        q = tuesdays.get(d, 10)
        out.append(f"{d},토스트,{q},5000,{q * 5000}")
    (tmp_path / "sales.csv").write_text("\n".join(out) + "\n", encoding="utf-8")
    fresh = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=0), "식빵")
    assert fresh["recommended_qty"] == 13  # 10 × (1 + 0.5 × 0.42) = 12.1 → 13
    assert any("들쭉날쭉" in n for n in fresh["notes"])

    plain = _line(
        build_recommendation(date(2026, 12, 15), safety_stock_pct=0, variability_z=0), "식빵"
    )
    assert plain["recommended_qty"] == 10


def test_pack_round_up_skipped_when_it_would_be_wasted(tmp_path, monkeypatch):
    """재고로 예상 소진은 채우는데 여유분 때문에 40장 묶음을 하나 더 사면 유통기한 안에 버린다 → 0."""
    _mini_store(tmp_path, monkeypatch, pack=40, shelf=3, stock=10)
    line = _line(build_recommendation(date(2026, 12, 15), 0, 5, 5), "식빵")
    assert line["recommended_qty"] == 0
    assert any("폐기 예상이라" in n for n in line["notes"])

    from restaurant_agent.features.sales_ordering import policy

    monkeypatch.setattr(policy, "PACK_WASTE_GUARD", False)
    assert _line(build_recommendation(date(2026, 12, 15), 0, 5, 5), "식빵")["recommended_qty"] == 40


def test_pack_round_up_kept_when_need_not_covered(tmp_path, monkeypatch):
    """예상 소진도 못 채우면 폐기가 나더라도 포장 하나는 산다."""
    _mini_store(tmp_path, monkeypatch, pack=40, shelf=3, stock=5)
    assert _line(build_recommendation(date(2026, 12, 15), 0, 5, 5), "식빵")["recommended_qty"] == 40


def test_slightly_small_order_is_reference_only(tmp_path, monkeypatch):
    """필요량의 80% 이상이면 '조금 모자람'(medium) → 참고, 그보다 적으면 수정 요청."""
    _mini_store(tmp_path, monkeypatch)
    small = find_order_mistakes(
        "s1", "빵집", [{"item": "식빵", "qty": 9, "unit": "장"}], date(2026, 12, 15), 5, 5
    )
    issue = _by_type(small, "order_too_small")
    assert issue["severity"] == "medium" and issue["action"] == "참고"
    assert small["proposed_items"] is None

    tiny = find_order_mistakes(
        "s2", "빵집", [{"item": "식빵", "qty": 5, "unit": "장"}], date(2026, 12, 15), 5, 5
    )
    issue = _by_type(tiny, "order_too_small")
    assert issue["severity"] == "high" and issue["action"] == "수정 요청"
    assert tiny["proposed_items"] == [{"item": "식빵", "qty": 11, "unit": "장"}]


def test_correction_notification_keywords_and_detail():
    from restaurant_agent.features.sales_ordering.notify import correction_notification

    note = correction_notification(
        {
            "order_id": "PO-1",
            "supplier": "한빛축산",
            "original_items": [{"item": "닭(10호)", "qty": 400, "unit": "마리"}],
            "proposed_items": [
                {"item": "닭(10호)", "qty": 70, "unit": "마리"},
                {"item": "치킨무", "qty": 60, "unit": "개"},
            ],
            "reasons": ["닭 400마리: 약 330마리 폐기 예상"],
            "delivery_date": "2026-12-16",
        }
    )
    head = note.headline()
    assert head.startswith(
        "[발주 수정 요청] 한빛축산 · 닭 400→70마리 · 치킨무 +60개 · 폐기 위험 · -"
    )
    assert "원" in head.split(" · ")[-1]
    assert "닭(10호): 400마리 → 70마리" in note.detail
    assert "치킨무: 60개 추가" in note.detail
    assert "거절하면 원래 발주를 그대로 둡니다" in note.detail


def test_correction_notification_many_changes_collapsed():
    from restaurant_agent.features.sales_ordering.notify import correction_notification

    items = ["닭(10호)", "치킨무", "식용유(18L)"]
    note = correction_notification(
        {
            "supplier": "한빛축산",
            "original_items": [{"item": i, "qty": 10} for i in items],
            "proposed_items": [{"item": i, "qty": 1} for i in items],
            "reasons": [],
        }
    )
    assert "외 1건" in note.headline()
    assert len(note.keywords) <= 5


def test_feature_registers_notifiers():
    from restaurant_agent.features.sales_ordering import FEATURE

    assert set(FEATURE.notifiers) == set(FEATURE.approval_required)


# ---- 2차 수정: 품절 수요, 주문 마감, 낮게 본 예측 ----------------------------------------

TUESDAYS = ("2026-11-17", "2026-11-24", "2026-12-01", "2026-12-08")


def test_lost_sales_raise_forecast_by_share(tmp_path, monkeypatch):
    """화요일마다 품절로 4개 못 팖: 반영 비율 50% → 화요일 예측 10 + 2 = 12."""
    from restaurant_agent.features.sales_ordering import policy
    from restaurant_agent.features.sales_ordering import tools as T

    _mini_store(tmp_path, monkeypatch)
    rows = "".join(f"{d},토스트,4\n" for d in TUESDAYS)
    (tmp_path / "lost_sales.csv").write_text("date,menu,qty\n" + rows, encoding="utf-8")
    monkeypatch.setattr(policy, "LOST_DEMAND_SHARE", 0.5)
    T._demand_usage.cache_clear()
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=0), "식빵")
    assert line["forecast_usage"] == 12
    monkeypatch.setattr(policy, "LOST_DEMAND_IN_FORECAST", False)
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=0), "식빵")
    assert line["forecast_usage"] == 10


def _cutoff_store(tmp_path, monkeypatch):
    _mini_store(tmp_path, monkeypatch)
    (tmp_path / "suppliers.csv").write_text(
        "supplier,min_order,delivery_fee,lead_days,order_cutoff\n빵집,0,0,1,15:00\n",
        encoding="utf-8",
    )


def test_order_deadline_and_late_supplier(tmp_path, monkeypatch):
    _cutoff_store(tmp_path, monkeypatch)
    early = build_recommendation(date(2026, 12, 15), now=datetime(2026, 12, 14, 14, 0))
    assert early["deadlines"] == [{"supplier": "빵집", "order_by": "2026-12-14 15:00"}]
    assert "late" not in early["by_supplier"]["빵집"]
    late = build_recommendation(date(2026, 12, 15), now=datetime(2026, 12, 14, 16, 0))
    info = late["by_supplier"]["빵집"]["late"]
    assert info["next_delivery"] == "2026-12-16" and "마감" in info["message"]


def test_order_after_cutoff_needs_confirmation(tmp_path, monkeypatch):
    from restaurant_agent.features.sales_ordering.tools import check_order_mistakes

    _cutoff_store(tmp_path, monkeypatch)
    args = {
        "order_id": "PO-1",
        "supplier": "빵집",
        "items": [{"item": "식빵", "qty": 10, "unit": "장"}],
        "delivery_date": "2026-12-15",
    }
    ok = check_order_mistakes.invoke({**args, "ordered_at": "2026-12-14T14:59:00+09:00"})
    assert "past_cutoff" not in {i["type"] for i in ok["issues"]}
    late = check_order_mistakes.invoke({**args, "ordered_at": "2026-12-14T15:30:00+09:00"})
    issue = next(i for i in late["issues"] if i["type"] == "past_cutoff")
    assert issue["action"] == "확인 필요" and "12/16" in issue["message"]
    bad = check_order_mistakes.invoke({**args, "ordered_at": "어제 밤"})
    assert bad["status"] == "error" and "ISO" in bad["message"]


def test_low_forecast_follows_recent_drop(tmp_path, monkeypatch):
    """화요일 사용량 20,20,10,10: 중앙값 15 지만 최근 2주는 10 → 폐기 판단용 낮은 예측 10."""
    from restaurant_agent.features.sales_ordering.tools import _daily_usage, forecast_usage

    _mini_store(tmp_path, monkeypatch)
    path = tmp_path / "sales.csv"
    text = path.read_text(encoding="utf-8")
    for d, q in zip(TUESDAYS, (20, 20, 10, 10), strict=True):
        text = text.replace(f"{d},토스트,10,5000,50000", f"{d},토스트,{q},5000,{q * 5000}")
    path.write_text(text, encoding="utf-8")
    tue = forecast_usage(date(2026, 12, 15), _daily_usage())["식빵"]
    assert tue["qty"] == 15 and tue["low"] == 10


def test_supplier_that_accepts_late_orders_gets_reference_only(tmp_path, monkeypatch):
    """지난 발주 3건이 모두 마감(15:00) 뒤였는데도 다음 날 납품으로 잡혔다 → 확인 필요 대신 참고."""
    from restaurant_agent.features.sales_ordering.tools import check_order_mistakes

    _cutoff_store(tmp_path, monkeypatch)
    rows = [
        f"PO-{d},{d},{date.fromisoformat(d).fromordinal(date.fromisoformat(d).toordinal() + 1)},"
        f"빵집,식빵,10,장,100,15:44"
        for d in ("2026-12-09", "2026-12-10", "2026-12-11")
    ]
    (tmp_path / "orders.csv").write_text(
        "order_id,order_date,delivery_date,supplier,item,qty,unit,unit_price,ordered_at\n"
        + "\n".join(rows)
        + "\n",
        encoding="utf-8",
    )
    out = check_order_mistakes.invoke(
        {
            "order_id": "PO-NEW",
            "supplier": "빵집",
            "items": [{"item": "식빵", "qty": 10, "unit": "장"}],
            "delivery_date": "2026-12-15",
            "ordered_at": "2026-12-14T15:44:00+09:00",
        }
    )
    kinds = {i["type"]: i for i in out["issues"]}
    assert "past_cutoff" not in kinds
    assert (
        kinds["past_cutoff_usual"]["action"] == "참고"
        and "3건" in kinds["past_cutoff_usual"]["message"]
    )
    rec = build_recommendation(date(2026, 12, 15), now=datetime(2026, 12, 14, 16, 0))
    assert rec["by_supplier"]["빵집"]["late"]["late_accepted"] == 3


def test_long_shelf_item_gets_bigger_buffer(tmp_path, monkeypatch):
    """유통기한 30일 이상은 버릴 위험이 거의 없어 여유분 30%: 화요일 필요 10 → 13."""
    _mini_store(tmp_path, monkeypatch, shelf=180)
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=5), "식빵")
    assert line["recommended_qty"] == 13 and any("오래 가는 품목" in n for n in line["notes"])
    _mini_store(tmp_path, monkeypatch, shelf=20)
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=5), "식빵")
    assert line["recommended_qty"] == 11


def test_waste_request_only_when_median_also_wastes(tmp_path, monkeypatch):
    """최근 2주만 덜 팔린 경우: 낮은 예측으로만 폐기면 수정 요청이 아니라 참고."""
    _mini_store(tmp_path, monkeypatch, shelf=3, pack=1)
    path = tmp_path / "sales.csv"
    text = path.read_text(encoding="utf-8")
    for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-08", "2026-12-09", "2026-12-10"):
        text = text.replace(f"{d},토스트,10,5000,50000", f"{d},토스트,5,5000,25000")
    path.write_text(text, encoding="utf-8")
    # 화·수·목 중앙값 7.5, 최근 2주 5 → 33개면 낮은 예측(15)·중앙값(22.5) 모두 폐기, 23개면 낮은 예측만
    big = find_order_mistakes(
        "PO-1", "빵집", [{"item": "식빵", "qty": 33, "unit": "장"}], date(2026, 12, 15), 5, 5
    )
    mid = find_order_mistakes(
        "PO-2", "빵집", [{"item": "식빵", "qty": 23, "unit": "장"}], date(2026, 12, 15), 5, 5
    )
    big_w = [i for i in big["issues"] if i["type"] == "order_too_large"]
    mid_w = [i for i in mid["issues"] if i["type"] == "order_too_large"]
    assert big_w and big_w[0]["action"] == "수정 요청"
    assert mid_w and mid_w[0]["action"] == "참고" and "덜 팔리면" in mid_w[0]["message"]


def test_pack_bigger_than_shelf_use_is_noted(tmp_path, monkeypatch):
    """하루 10장, 유통기한 3일(30장)인데 100장 묶음: 발주로는 못 푸는 문제라고 알린다."""
    _mini_store(tmp_path, monkeypatch, pack=100, shelf=3)
    line = _line(build_recommendation(date(2026, 12, 15), safety_stock_pct=5), "식빵")
    assert line["recommended_qty"] == 100
    assert any("소포장" in n for n in line["notes"])


def test_rising_demand_uses_recent_two_weeks(tmp_path, monkeypatch):
    """화요일 10,10,14,14: 중앙값 12 지만 최근 2주 14 → 늘고 있으니 14 로 예측."""
    from restaurant_agent.features.sales_ordering.tools import _daily_usage, forecast_usage

    _mini_store(tmp_path, monkeypatch)
    path = tmp_path / "sales.csv"
    text = path.read_text(encoding="utf-8")
    for d, q in zip(TUESDAYS, (10, 10, 14, 14), strict=True):
        text = text.replace(f"{d},토스트,10,5000,50000", f"{d},토스트,{q},5000,{q * 5000}")
    path.write_text(text, encoding="utf-8")
    tue = forecast_usage(date(2026, 12, 15), _daily_usage())["식빵"]
    assert tue["qty"] == 14 and "증가" in tue["basis"] and tue["low"] == 12


def test_below_min_order_suggests_items_to_pull_forward(tmp_path, monkeypatch):
    """하루 10장 × 100원 = 1,000원 주문인데 최소 주문액 3,000원: 유통기한 20일 식빵을 미리 채우라고 제안."""
    _mini_store(tmp_path, monkeypatch, suppliers="빵집,3000,500")
    rec = build_recommendation(date(2026, 12, 15), safety_stock_pct=0)
    below = rec["by_supplier"]["빵집"]["below_min_order"]
    fill = below["fill_suggestions"]
    assert fill and fill[0]["item"] == "식빵"
    assert sum(f["est_cost"] for f in fill) >= below["short_by"]
    assert "미리 채우면 맞출 수 있습니다" in below["message"]


def test_stock_that_expires_before_delivery_is_not_counted(tmp_path, monkeypatch):
    """화요일에 받은 4일짜리 재고는 금요일에 상한다 → 토요일 납품분의 재고로 치지 않는다.

    (282 브런치 루꼴라·생바질: 상할 재고를 믿고 0을 추천해 폐기와 품절이 같이 나던 문제)
    """
    _mini_store(tmp_path, monkeypatch, shelf=4, stock=60)
    # 60장 = 12/12(토) 입고분 → 12/15(화)까지만 쓸 수 있다
    (tmp_path / "orders.csv").write_text(
        "order_id,order_date,delivery_date,supplier,item,qty,unit,unit_price\n"
        "PO-1,2026-12-11,2026-12-12,빵집,식빵,80,장,100\n",
        encoding="utf-8",
    )
    line = _line(build_recommendation(date(2026, 12, 17), safety_stock_pct=0), "식빵")
    assert line["stock_at_delivery"] == 0  # 12/15 사용 뒤 남은 50장은 그날 기한이 끝남
    assert line["recommended_qty"] == 10

    # 나이를 모르는 재고(입고 기록 없음)는 예전처럼 그대로 친다
    (tmp_path / "orders.csv").write_text(
        "order_id,order_date,delivery_date,supplier,item,qty,unit,unit_price\n", encoding="utf-8"
    )
    line = _line(build_recommendation(date(2026, 12, 17), safety_stock_pct=0), "식빵")
    assert line["stock_at_delivery"] == 40  # 60 - 12/15·12/16 사용 20


def test_conservative_owner_skips_pack_bought_only_because_stock_expires(tmp_path, monkeypatch):
    """폐기 균형: 상할 재고 때문에만 새로 사는 포장이 대부분 버려지면,
    보수적(여유분 5% 이하) 사장님은 사지 않고 품절 회피 사장님은 산다."""
    _mini_store(tmp_path, monkeypatch, shelf=4, stock=60, pack=100)
    (tmp_path / "orders.csv").write_text(
        "order_id,order_date,delivery_date,supplier,item,qty,unit,unit_price\n"
        "PO-1,2026-12-11,2026-12-12,빵집,식빵,100,장,100\n",
        encoding="utf-8",
    )
    target = date(2026, 12, 17)
    avoid = _line(build_recommendation(target, safety_stock_pct=10), "식빵")
    careful = _line(build_recommendation(target, safety_stock_pct=5), "식빵")
    assert avoid["recommended_qty"] == 100  # 4일 동안 40장 쓰는데 100장 묶음 → 60% 버림
    assert careful["recommended_qty"] == 0
    assert any("사지 않음" in n for n in careful["notes"])


def test_risk_tolerance_with_explanation_is_read():
    from restaurant_agent.core.profile import OwnerProfile

    p = OwnerProfile.load(
        EXAMPLES / "282brunch" / "agent" / "sales_ordering" / "owner_profile_waste_first.json"
    )
    assert ordering_policy(p) == {"safety_stock_pct": 5.0, "max_waste_pct": 2.0}
