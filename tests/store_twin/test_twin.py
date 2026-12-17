"""매장 트윈 계산: 긴급 휴무 → 시간대별 손실 → 호출 vs 발주 줄이기 (모델 없이)."""

from datetime import UTC, datetime, timedelta

import pytest

from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.store_twin import tools as TT
from restaurant_agent.features.store_twin import twin as T

from .conftest import BRUNCH

FRI_CLOSE = "2026-12-18T15:10:00+09:00"  # 금요일 마감 직후, 토요일 발주 넣기 전


def _absent(staff_id, day, reported_at, reason=""):
    return E.plan_urgent_absence(staff_id, day, None, reason, reported_at)


def test_capacity_from_history_is_positive_and_ordered():
    caps = T.capacity_per_person()
    for role in ("주방", "홀"):
        assert 0 < caps["보통"][role] <= caps["잘 버팀"][role]


def test_slot_demand_uses_only_days_before_the_report():
    d = T.slot_demand(datetime(2026, 12, 19).date(), known_before=datetime(2026, 12, 19).date())
    assert len(d["dates"]) == 4
    assert all(x < "2026-12-19" for x in d["dates"])
    peak = d["slots"][11 * 60]
    assert peak["mains"] > 0 and peak["menus"]


def test_covered_absence_keeps_order():
    """대타를 구하면 인원이 그대로 → 발주 그대로, 승인 요청 없음."""
    assert _absent("E06", "2026-12-17", "2026-12-16T21:40:00+09:00")["status"] == "covered"
    p = TT.plan("E06", "2026-12-17")
    assert p["decision"] == "no_change"
    assert p["order_plan"] is None
    assert p["lost_sales_range_krw"] == [0, 0]


def test_kitchen_gap_on_saturday_recommends_call_and_keeps_order():
    """토요일 주방 숙련자 결근, 대타 없음 → 피크 손실 > 호출 비용 → 호출 권장."""
    assert _absent("E01", "2026-12-19", FRI_CLOSE)["status"] == "no_cover"
    p = TT.plan("E01", "2026-12-19")
    assert p["decision"] == "call"
    assert p["call_cost_krw"] == 72000
    low, high = p["lost_sales_range_krw"]
    assert 0 < low < high
    assert p["call_saves_profit_krw"] > p["call_cost_krw"]
    lost = [s for s in p["slots"] if s["lost_pct"] > 0]
    assert lost and all("10:00" <= s["slot"] <= "13:00" for s in lost)  # 피크조 시간에만 손실
    assert all(s["kitchen"] == "3→2" for s in p["slots"] if s["slot"] < "13:00")
    # 호출이 안 될 때의 대안(발주 줄이기)도 함께 계산된다 — 기능 1 추천보다 늘리지 않는다
    for x in p["order_plan"]["lines"]:
        assert x["new_qty"] <= x["base_qty"]


def test_no_call_owner_profile_cuts_order(monkeypatch):
    """개인화: 일용직을 안 부르는 사장님이면 같은 결근에 발주 줄이기를 권한다."""
    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    _absent("E01", "2026-12-19", FRI_CLOSE)
    p = TT.plan("E01", "2026-12-19")
    assert p["decision"] == "cut_order"
    assert p["call_cost_krw"] == 0
    plan = p["order_plan"]
    assert plan["by_supplier"] and plan["saved_krw"] > 0
    now = datetime(2026, 12, 18, 15, 10)
    for s in plan["by_supplier"]:
        assert (
            s["order_by"] is None or datetime.fromisoformat(s["order_by"]) >= now
        )  # 아직 주문 가능
        assert all(c["new_qty"] < c["base_qty"] for c in s["cuts"])
        cut_items = {c["item"]: c["new_qty"] for c in s["cuts"]}
        for it in s["order_items"]:  # 완성 발주서에 조정 수량이 들어간다
            if it["item"] in cut_items:
                assert it["qty"] == cut_items[it["item"]]


def test_stockout_averse_owner_cuts_less(monkeypatch):
    _absent("E01", "2026-12-19", FRI_CLOSE)
    averse = T.plan_absence_orders(
        "E01", "2026-12-19", None, 10, 4, stockout_first=True, allow_calls=False
    )
    normal = T.plan_absence_orders(
        "E01", "2026-12-19", None, 10, 4, stockout_first=False, allow_calls=False
    )
    assert averse["order_plan"]["saved_krw"] <= normal["order_plan"]["saved_krw"]


def test_same_morning_report_cannot_call_for_open_shift():
    """시작 2시간 전보다 늦게 연락받은 칸은 호출할 수 없다고 본다."""
    _absent("E01", "2026-12-19", "2026-12-19T06:20:00+09:00")
    p = TT.plan("E01", "2026-12-19")
    callable_ = {g["cell"]: g["callable"] for g in p["gaps"]}
    assert callable_["12/19(토) 07:00-10:00 주방"] is False
    assert callable_["12/19(토) 10:00-13:00 주방"] is True
    assert p["call_cost_krw"] == 36000


def test_small_hall_gap_on_sunday_keeps_order():
    _absent("E07", "2026-12-20", "2026-12-20T07:00:00+09:00")
    p = TT.plan("E07", "2026-12-20")
    assert p["decision"] == "no_change"
    assert "발주 그대로" in p["why"]


def test_second_absence_same_day_stacks_on_first():
    """같은 날 두 번째 결근은 첫 결근이 반영된 근무표 위에서 계산한다 (주방이 병목이면 홀 공백은 추가 손실 없음)."""
    _absent("E01", "2026-12-19", FRI_CLOSE)
    r = _absent("E08", "2026-12-19", "2026-12-18T15:30:00+09:00")
    assert r["status"] == "partially_covered"
    p = TT.plan("E08", "2026-12-19")
    peak = next(s for s in p["slots"] if s["slot"] == "11:00")
    assert peak["kitchen"] == "2"  # E01 이 이미 빠진 상태
    assert peak["hall"] == "3→2"
    assert p["decision"] == "no_change"


def test_not_handled_yet():
    assert TT.plan("E01", "2026-12-19")["status"] == "not_handled"


def test_apply_cut_writes_order_drafts_once(monkeypatch, brunch_env):
    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    _absent("E01", "2026-12-19", FRI_CLOSE)
    r = TT._apply_cut("E01", "2026-12-19")
    assert r["status"] == "applied"
    files = list((brunch_env / "order_drafts").glob("*.md"))  # 발주서만 (장부·소진 보정 파일 제외)
    assert len(files) == len(r["drafts"]) > 0
    text = files[0].read_text(encoding="utf-8")
    assert "긴급 결근" in text
    assert "강민준" not in text  # 거래처로 가는 문서에 직원 이름을 쓰지 않는다
    assert TT._apply_cut("E01", "2026-12-19")["status"] == "duplicate"


def test_request_call_writes_outbox(brunch_env):
    _absent("E01", "2026-12-19", FRI_CLOSE)
    r = TT._request_call("E01", "2026-12-19")
    assert r["status"] == "sent" and r["cost_krw"] == 72000
    text = open(r["file"], encoding="utf-8").read()
    assert "주방" in text and "독감" not in text


@pytest.mark.parametrize(
    ("profile", "expected"),
    [("owner_profile.json", "request_on_call_staff"), ("no_call", "apply_absence_order_cut")],
)
def test_followup_guarantees_next_step(monkeypatch, profile, expected):
    if profile == "no_call":
        monkeypatch.setenv(
            "OWNER_PROFILE_PATH",
            str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json"),
        )
    since = datetime.now(UTC) - timedelta(seconds=5)
    _absent("E01", "2026-12-19", FRI_CLOSE, "독감")
    [f] = TT.pending_absence_followups(since)
    assert f.name == expected
    assert f.args == {"staff_id": "E01", "date": "2026-12-19"}
    assert "독감" not in f.description  # 결근 사유는 쓰지 않는다
    # 이번 실행 전에 처리된 결근에는 다시 묻지 않는다
    assert TT.pending_absence_followups(datetime.now(UTC) + timedelta(seconds=5)) == []


def test_followup_silent_when_covered():
    since = datetime.now(UTC) - timedelta(seconds=5)
    _absent("E06", "2026-12-17", "2026-12-16T21:40:00+09:00")
    assert TT.pending_absence_followups(since) == []


def test_applied_cut_is_not_refilled_by_daily_close(monkeypatch, brunch_env):
    """발주 줄이기를 승인하면 기능 1 매출 마감 추천이 줄인 수량을 평소대로 다시 채우지 않는다."""
    from restaurant_agent.features.sales_ordering import tools as so

    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    pol = TT._profile_policy()  # 기능 1 매출 마감도 같은 프로필 기준(여유분·폐기 한도)으로 추천한다
    args = {
        "target_date": "2026-12-19",
        "now": FRI_CLOSE,
        "max_waste_pct": pol["max_waste_pct"],
        "safety_stock_pct": pol["safety_stock_pct"],
    }
    _absent("E01", "2026-12-19", FRI_CLOSE)
    cut_items = {
        c["item"]
        for s in TT.plan("E01", "2026-12-19")["order_plan"]["by_supplier"]
        if s["delivery_date"] == "2026-12-19"
        for c in s["cuts"]
    }
    r = TT._apply_cut("E01", "2026-12-19")
    assert r["status"] == "applied"
    assert cut_items
    after = {x["item"]: x for x in so.recommend_order.invoke(args)["lines"]}
    for item in cut_items:
        assert after[item]["recommended_qty"] == 0, item  # 줄인 발주서 위에 다시 얹지 않는다
    noted = [n for x in after.values() for n in x["notes"] if "직원 결근으로 일손 부족" in n]
    assert noted and all("강민준" not in n for n in noted)  # 보고에 직원 이름을 쓰지 않는다
    # 다시 적용해도(중복) 두 번 빼지 않는다
    assert TT._apply_cut("E01", "2026-12-19")["status"] == "duplicate"
    assert {x["item"]: x["recommended_qty"] for x in so.recommend_order.invoke(args)["lines"]} == {
        k: v["recommended_qty"] for k, v in after.items()
    }


def _close_drafts(day="2026-12-19", now="2026-12-18T15:00:00+09:00"):
    """기능 1 매출 마감처럼 그날 납품분 발주서를 거래처별로 승인해 둔다."""
    from restaurant_agent.features.sales_ordering import tools as so

    pol = TT._profile_policy()
    rec = so.recommend_order.invoke(
        {
            "target_date": day,
            "now": now,
            "max_waste_pct": pol["max_waste_pct"],
            "safety_stock_pct": pol["safety_stock_pct"],
        }
    )
    by: dict[str, list] = {}
    for x in rec["lines"]:
        if x["recommended_qty"] > 0:
            by.setdefault(x["supplier"], []).append(
                {"item": x["item"], "qty": x["recommended_qty"], "unit": x["unit"]}
            )
    for sup, items in by.items():
        so.submit_order_draft.invoke({"supplier": sup, "items": items, "delivery_date": day})
    return {i["item"]: i["qty"] for v in by.values() for i in v}


def _ordered(day: str) -> dict[str, float]:
    from restaurant_agent.features.sales_ordering import tools as so

    out: dict[str, float] = {}
    for x in so._orders():
        if x["delivery_date"].isoformat() == day:
            out[x["item"]] = out.get(x["item"], 0) + x["qty"]
    return out


def test_cut_corrects_drafts_already_approved_at_daily_close(monkeypatch, brunch_env):
    """매출 마감(15:00) 발주서를 이미 승인한 뒤 결근(15:10) → 새 발주서 대신 그 발주서를 고친다."""
    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    before = _close_drafts()
    _absent("E01", "2026-12-19", FRI_CLOSE)
    r = TT._apply_cut("E01", "2026-12-19")
    assert r["status"] == "applied"
    fixed = {c["supplier"] for c in r["corrections"] if c["delivery_date"] == "2026-12-19"}
    assert "미금베이커리" in fixed
    assert all(c["status"] == "corrected" for c in r["corrections"])
    after = _ordered("2026-12-19")
    assert (
        after["우유식빵(샌드위치용)"] < before["우유식빵(샌드위치용)"]
    )  # 이중 발주서 없이 줄어든다
    assert all(after.get(i, 0) <= q for i, q in before.items())  # 늘리지는 않는다
    assert not any(d["delivery_date"] == "2026-12-19" for d in r["drafts"])


def test_cut_alerts_owner_for_what_it_cannot_cut(monkeypatch, brunch_env):
    """마감이 지나고 다음 납품 전에 상하는 재료는 줄일 수 없으니 사장님 알림으로 남긴다."""
    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    from restaurant_agent.features.sales_ordering import tools as so

    real = so._first_changeable_delivery

    def bread_spoils(info, day, now):
        # 식빵: 결근일 납품분 마감이 지났고 다음 납품 전에 상한다고 가정
        return None if info.supplier == "미금베이커리" else real(info, day, now)

    monkeypatch.setattr(so, "_first_changeable_delivery", bread_spoils)
    _absent("E01", "2026-12-19", FRI_CLOSE)
    p = TT.plan("E01", "2026-12-19")
    left = p["order_plan"]["cannot_cut"]
    assert [x["item"] for x in left] == ["우유식빵(샌드위치용)"]
    assert all(x["value_krw"] >= so.CANNOT_CUT_ALERT_KRW for x in left)
    r = TT._apply_cut("E01", "2026-12-19")
    assert r["status"] == "applied"
    alert = r["owner_alert"]
    assert alert["title"].startswith("[발주 조정 못 함] 12/19(토) 결근")
    assert "우유식빵(샌드위치용) (미금베이커리): 약 1.1봉(20매)" in alert["body"]
    assert "강민준" not in alert["body"]
    saved = (brunch_env / "alerts.jsonl").read_text(encoding="utf-8")
    assert "발주 조정 못 함" in saved


def test_followup_says_which_orders_are_corrected_and_which_are_new(monkeypatch, brunch_env):
    """승인 문구: 이미 넣은 발주를 고치는지, 새 발주서인지 나눠 보여 준다 (사장님이 모르고 승인하지 않게)."""
    from datetime import UTC, datetime, timedelta

    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    _close_drafts()
    since = datetime.now(UTC) - timedelta(minutes=1)
    _absent("E01", "2026-12-19", FRI_CLOSE)
    (f,) = TT.pending_absence_followups(since)
    assert f.name == "apply_absence_order_cut"
    assert "이미 넣은 발주 수정: 12/19(토) 미금베이커리 우유식빵(샌드위치용) 8→" in f.description
    assert "새 발주서: 12/23(수) 이천계란농장" in f.description
    assert "줄인 발주서를 만들까요" not in f.description


def test_cannot_cut_only_still_asks_alerts_and_adjusts(monkeypatch, brunch_env):
    """줄일 발주가 없고 못 줄이는 재료만 있어도 승인을 묻고, 알림·소진 보정을 남긴다."""
    from datetime import UTC, datetime, timedelta

    from restaurant_agent.features.sales_ordering import tools as so

    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    monkeypatch.setattr(so, "_first_changeable_delivery", lambda info, day, now: None)
    since = datetime.now(UTC) - timedelta(minutes=1)
    _absent("E01", "2026-12-19", FRI_CLOSE)
    (f,) = TT.pending_absence_followups(since)
    assert "발주로 줄일 수 있는 건 없습니다" in f.description
    assert "알림으로 남깁니다" in f.description
    r = f.execute()
    assert r["status"] == "applied" and r["owner_alert"] and not r["drafts"]
    assert so.usage_adjustments_path().exists()  # 다음 발주가 결근을 안다


def test_second_absence_same_day_keeps_loss_range_ordered(monkeypatch, brunch_env):
    """같은 날 두 번째 결근: 늘어난 손실만 세서 '잘 버팀'이 더 클 수 있다 → 범위는 작은 쪽~큰 쪽,
    품절 회피 사장님은 손실이 작은 쪽 기준으로 (전: [462,300, 416,200] 으로 뒤집히고 더 많이 줄임)."""
    monkeypatch.setenv(
        "OWNER_PROFILE_PATH", str(BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json")
    )
    _absent("E01", "2026-12-19", FRI_CLOSE)
    _absent("E00", "2026-12-19", "2026-12-18T15:30:00+09:00")
    p = TT.plan("E00", "2026-12-19")
    sc = p["scenarios"]
    assert sc["잘 버팀"]["lost_sales_krw"] > sc["보통"]["lost_sales_krw"]  # 뒤집히는 장면인지
    low, high = p["lost_sales_range_krw"]
    assert low <= high
    assert [low, high] == sorted(s["lost_sales_krw"] for s in sc.values())

    picked = T.plan_absence_orders("E00", "2026-12-19", stockout_first=True)
    assert picked["order_basis"].startswith("보통(손실 하한)")
    normal = T.plan_absence_orders("E00", "2026-12-19", stockout_first=False)
    assert picked["order_plan"]["less_usage"] == normal["order_plan"]["less_usage"]
