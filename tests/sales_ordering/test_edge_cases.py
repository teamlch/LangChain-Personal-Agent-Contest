"""예외 상황 회귀 테스트: 이상한 입력·망가진 데이터에도 멈추지 않고, 알아듣게 알려준다."""

import json
import shutil
from pathlib import Path

import pytest

from restaurant_agent.features.sales_ordering import tools as T
from restaurant_agent.features.sales_ordering.notify import (
    correction_notification,
    draft_notification,
)

EXAMPLES = Path(__file__).resolve().parents[2] / "data" / "examples" / "sales_ordering"
CHICKEN = {"item": "닭(10호)", "unit": "마리"}


@pytest.fixture
def data(tmp_path, monkeypatch):
    """예제 데이터 복사본 (망가뜨려도 되는)."""
    for f in EXAMPLES.glob("*.csv"):
        shutil.copy(f, tmp_path / f.name)
    monkeypatch.setenv("SALES_ORDERING_DATA_DIR", str(tmp_path))
    return tmp_path


def _check(**kw):
    args = {"order_id": "PO-X", "supplier": "한빛축산", "delivery_date": "2026-12-16", **kw}
    return T.check_order_mistakes.invoke(args)


def _types(out):
    return {i["type"]: i for i in out["issues"]}


# ---- 이상한 수량·품목 -----------------------------------------------------------


@pytest.mark.parametrize("qty", ["nan", "inf", "-inf", float("nan"), "사백", None])
def test_unreadable_qty_is_invalid_not_crash(data, qty):
    out = _check(items=[{**CHICKEN, "qty": qty}])
    assert out["status"] == "확인 필요"
    assert "invalid_qty" in _types(out)
    assert "NaN" not in json.dumps(out) and "Infinity" not in json.dumps(out)


@pytest.mark.parametrize("item", [None, "", "   "])
def test_missing_item_name(data, item):
    out = _check(items=[{"item": item, "qty": 1}])
    issue = _types(out)["missing_item_name"]
    assert issue["action"] == "확인 필요"


def test_huge_qty_without_delivery_date_still_compared_with_sales(data):
    """납품일을 몰라도 재고 기준일 다음 날로 보고 매출과 비교한다."""
    out = T.check_order_mistakes.invoke(
        {"order_id": "PO-X", "supplier": "한빛축산", "items": [{**CHICKEN, "qty": 1e12}]}
    )
    assert out["delivery_date"] == "2026-12-16" and out["delivery_date_assumed"] is True
    found = _types(out)
    assert found["order_too_large"]["action"] == "수정 요청"
    assert found["qty_outlier"]["action"] == "확인 필요"  # 10배 이상은 입력 실수 의심


def test_order_id_with_fake_date_digits(data):
    out = T.check_order_mistakes.invoke(
        {"order_id": "PO-99999999", "supplier": "한빛축산", "items": [{**CHICKEN, "qty": 70}]}
    )
    assert out["status"] != "error" and out["delivery_date_assumed"] is True


@pytest.mark.parametrize("d", ["2026-12-14", "2026-12-15", "2020-01-01"])
def test_past_delivery_date_flagged(data, d):
    out = _check(items=[{**CHICKEN, "qty": 70}], delivery_date=d)
    assert _types(out)["past_delivery"]["action"] == "확인 필요"


def test_slash_date_accepted_and_garbage_date_explained(data):
    assert _check(items=[{**CHICKEN, "qty": 70}], delivery_date="2026/12/16")["status"] != "error"
    out = _check(items=[{**CHICKEN, "qty": 70}], delivery_date="내일")
    assert out["status"] == "error" and "12월 18일처럼 적어 주세요" in out["message"]
    # 사람이 적는 날짜도 읽는다
    assert _check(items=[{**CHICKEN, "qty": 70}], delivery_date="12월 16일")["delivery_date"] == (
        "2026-12-16"
    )


@pytest.mark.parametrize(
    "kw",
    [
        {"safety_stock_pct": -50},
        {"safety_stock_pct": 1e9},
        {"max_waste_pct": -1},
        {"safety_stock_pct": float("nan")},
    ],
)
def test_out_of_range_percentages_rejected(data, kw):
    out = _check(items=[{**CHICKEN, "qty": 70}], **kw)
    assert out["status"] == "error" and "사이여야" in out["message"]


def test_recommend_rejects_far_future_and_absurd_demand(data):
    assert "30일" in T.recommend_order.invoke({"target_date": "2027-06-01"})["message"]
    out = T.recommend_order.invoke({"target_date": "2026-12-16", "demand_adjustment_pct": 10000})
    assert out["status"] == "error"


# ---- 발주서 파일 ------------------------------------------------------------------


@pytest.mark.parametrize("qty", [-5, 0, "nan", "칠십"])
def test_order_file_not_written_for_bad_qty(data, qty, tmp_path, monkeypatch):
    monkeypatch.setenv("ORDER_DRAFTS_DIR", str(tmp_path / "drafts"))
    monkeypatch.setattr(T, "drafts_dir", lambda: tmp_path / "drafts")
    out = T.submit_order_draft.invoke({"supplier": "한빛축산", "items": [{**CHICKEN, "qty": qty}]})
    assert out["status"] == "error"
    assert not (tmp_path / "drafts").exists() or not any((tmp_path / "drafts").iterdir())


def test_empty_correction_not_written(data, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "drafts_dir", lambda: tmp_path / "drafts")
    out = T.request_order_correction.invoke(
        {
            "order_id": "PO-X",
            "supplier": "한빛축산",
            "original_items": [{**CHICKEN, "qty": 400}],
            "proposed_items": [],
            "reasons": ["x"],
        }
    )
    assert out["status"] == "error" and "품목이 하나도" in out["message"]


def test_supplier_name_cannot_escape_drafts_dir(data, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "drafts_dir", lambda: tmp_path / "drafts")
    out = T.submit_order_draft.invoke({"supplier": "../../evil", "items": [{**CHICKEN, "qty": 1}]})
    assert Path(out["file"]).resolve().parent == (tmp_path / "drafts").resolve()


# ---- 망가진 데이터 -----------------------------------------------------------------


def _append(path, line):
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


@pytest.mark.parametrize(
    "file,line",
    [
        ("sales.csv", "2026-02-30,치킨,1,1,1"),  # 없는 날짜
        ("sales.csv", "2026-12-15,치킨,많이,1,1"),  # 글자 수량
        ("orders.csv", "PO-BAD,어제,2026-12-16,한빛축산,닭(10호),1,마리,6500"),
        ("inventory.csv", "2026-12-15,치킨무,???,개"),
    ],
)
def test_bad_row_skipped_with_warning(data, file, line):
    _append(data / file, line)
    out = T.recommend_order.invoke({"target_date": "2026-12-16"})
    assert out["status"] == "ok"
    assert any(file in w and "건너뜀" in w for w in out["data_warnings"])


def test_bad_optional_column_defaults(data):
    items = (data / "items.csv").read_text(encoding="utf-8").splitlines()
    items = [items[0] + ",daily_loss"] + [line + ",abc" for line in items[1:]]
    (data / "items.csv").write_text("\n".join(items) + "\n", encoding="utf-8")
    assert T.recommend_order.invoke({"target_date": "2026-12-16"})["status"] == "ok"


def test_excel_cp949_csv_readable(data):
    """한국어 윈도우 엑셀 기본 'CSV' 저장(cp949)도 읽는다."""
    text = (data / "items.csv").read_text(encoding="utf-8")
    (data / "items.csv").write_bytes(text.encode("cp949"))
    assert T.recommend_order.invoke({"target_date": "2026-12-16"})["status"] == "ok"


def test_all_items_broken_is_clear_error(data):
    lines = (data / "items.csv").read_text(encoding="utf-8").splitlines()
    head = lines[0].split(",")
    col = head.index("unit_price")
    bad = []
    for line in lines[1:]:
        cells = line.split(",")
        cells[col] = "비쌈"
        bad.append(",".join(cells))
    (data / "items.csv").write_text("\n".join([lines[0], *bad]) + "\n", encoding="utf-8")
    out = T.recommend_order.invoke({"target_date": "2026-12-16"})
    assert out["status"] == "error" and out["data_warnings"]


# ---- 알림 --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "proposed",
    [None, "닭 70", ["닭 70"], [{"qty": 3}], [{"item": "닭(10호)", "qty": "nan"}]],
)
def test_correction_notification_survives_bad_args(data, proposed):
    note = correction_notification(
        {
            "supplier": "한빛축산",
            "original_items": [{**CHICKEN, "qty": 400}],
            "proposed_items": proposed,
            "reasons": "폐기 예상",
        }
    )
    assert "수량 확인 필요" in note.headline()
    assert "승인해도 발주서는 만들어지지 않습니다" in note.detail


def test_reasons_as_plain_string(data):
    note = correction_notification(
        {
            "supplier": "한빛축산",
            "original_items": [{**CHICKEN, "qty": 400}],
            "proposed_items": [{**CHICKEN, "qty": 70}],
            "reasons": "닭 폐기 예상",
        }
    )
    assert "폐기 위험" in note.headline() and "  - 닭 폐기 예상" in note.detail


def test_draft_notification_flags_bad_items(data):
    assert "품목 없음" in draft_notification({"supplier": "x", "items": None}).headline()
    note = draft_notification({"supplier": "x", "items": [{**CHICKEN, "qty": -1}]})
    assert "수량 확인 필요" in note.headline()


# ---- 한계 개선: 터무니없는 수량, 참/거짓 수량 -------------------------------------------


@pytest.mark.parametrize("qty", [True, False])
def test_boolean_qty_is_invalid(data, qty):
    assert T._try_num(qty) is None
    out = _check(items=[{**CHICKEN, "qty": qty}])
    assert "invalid_qty" in _types(out)


def test_huge_numbers_shortened_in_notification(data):
    note = correction_notification(
        {
            "supplier": "한빛축산",
            "original_items": [{**CHICKEN, "qty": 1e12}],
            "proposed_items": [{**CHICKEN, "qty": 70}],
            "reasons": ["폐기 예상"],
        }
    )
    assert "닭 1조→70마리" in note.headline()
    assert "-6,500조원" in note.headline()
    assert "평소 76마리의 131.6억배" in note.detail  # 원래 입력이 왜 이상한지
    assert "수량 확인 필요" not in note.headline()  # 수정안(70마리)은 정상


def test_unusual_proposal_needs_check(data):
    note = correction_notification(
        {
            "supplier": "한빛축산",
            "original_items": [{**CHICKEN, "qty": 70}],
            "proposed_items": [{**CHICKEN, "qty": 7000}],
            "reasons": ["품절 예상"],
        }
    )
    assert "수량 확인 필요" in note.headline()
    assert "평소 76마리의 92.1배" in note.detail


def test_unusual_draft_needs_check(data):
    huge = draft_notification({"supplier": "한빛축산", "items": [{**CHICKEN, "qty": 1.5e9}]})
    assert "수량 확인 필요" in huge.headline() and "15억마리" in huge.detail
    normal = draft_notification({"supplier": "한빛축산", "items": [{**CHICKEN, "qty": 70}]})
    assert "수량 확인 필요" not in normal.headline()


def test_item_without_history_is_not_flagged(data):
    note = draft_notification(
        {"supplier": "한빛축산", "items": [{"item": "신메뉴재료", "qty": 9999}]}
    )
    assert "수량 확인 필요" not in note.headline()


@pytest.mark.parametrize("cutoff", ["24:00", "9:30", "다섯시"])
def test_supplier_cutoff_formats(data, cutoff):
    (data / "suppliers.csv").write_text(
        f"supplier,min_order,delivery_fee,lead_days,order_cutoff\n한빛축산,0,0,1,{cutoff}\n",
        encoding="utf-8",
    )
    T._suppliers.cache_clear()
    terms = T._suppliers().get("한빛축산")
    if cutoff == "다섯시":  # 못 읽는 행은 건너뛰고 경고
        assert terms is None and any("suppliers.csv" in w for w in T.data_warnings())
    else:
        assert terms["order_cutoff"] == {"24:00": "23:59", "9:30": "09:30"}[cutoff]
