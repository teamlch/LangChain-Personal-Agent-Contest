"""기능 3 테스트. 모델 호출 없이 도구·엔진 단위로 검증한다.

예제 데이터(data/examples/shift_scheduler)는 읽기만 하고, 초안·공지 상태는 tmp 폴더에 쓴다.
"""

import json

import pytest

from restaurant_agent.features.shift_scheduler import FEATURE
from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.shift_scheduler import tools as T


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("SHIFT_SCHEDULER_DATA_DIR", raising=False)
    return tmp_path / "state"


def test_feature_contract():
    assert FEATURE.name == "shift_scheduler"
    assert "publish_schedule" in FEATURE.approval_required


def test_manager_constraints_are_read_only():
    """관리자 영역(평가·근태·불화)을 고치는 도구가 없어야 한다."""
    names = {t.name for t in FEATURE.tools}
    assert not any(
        n.startswith(("update_manager", "set_manager", "rate_", "evaluate_")) for n in names
    )


# ---- 데이터 파싱 -------------------------------------------------------------------


def test_parse_availability_ranges_lists_and_wraparound():
    av = D.parse_availability("월-금,일 17:00-24:00; 토 15:00-22:00")
    assert av[0] == [(17 * 60, 24 * 60)]  # 월
    assert av[6] == [(17 * 60, 24 * 60)]  # 일
    assert av[5] == [(15 * 60, 22 * 60)]  # 토
    assert sorted(D.parse_availability("수-월 15:00-24:00")) == [0, 2, 3, 4, 5, 6]


def test_break_rule():
    assert D.required_break_min(3 * 60) == 0
    assert D.required_break_min(5 * 60) == 30
    assert D.required_break_min(9 * 60) == 60


def test_week_start_must_be_monday():
    result = T.estimate_staffing_needs.invoke({"week_start": "2026-12-22"})
    assert result["status"] == "error"


# ---- 읽기 도구 ---------------------------------------------------------------------


def test_roster_and_constraints_load():
    roster = T.load_staff_roster.invoke({})
    assert roster["status"] == "ok" and roster["count"] == 9
    constraints = T.load_manager_constraints.invoke({})["constraints"]
    assert ["S03", "S05"] in constraints["do_not_pair"]
    assert not any(k.startswith("_") for k in constraints)


def test_requests_filter_by_status():
    pending = T.load_staff_requests.invoke({"week_start": "2026-12-21"})
    assert {r["request_id"] for r in pending["requests"]} == {"R-001", "R-002", "R-005", "R-006"}
    applied = T.load_staff_requests.invoke({"week_start": "2026-12-14", "status": "applied"})
    assert [r["request_id"] for r in applied["requests"]] == ["R-004"]


def test_get_request_returns_week():
    r = T.get_staff_request.invoke({"request_id": "R-006"})
    assert r["week_start"] == "2026-12-21" and r["request"]["type"] == "swap"
    assert T.get_staff_request.invoke({"request_id": "R-999"})["status"] == "not_found"


def test_staffing_needs_use_forecast_and_event_adjustment():
    base = T.estimate_staffing_needs.invoke({"week_start": "2026-12-21"})
    xmas_eve = [n for n in base["needs"] if n["date"] == "2026-12-24" and n["shift_id"] == "close"]
    assert {n["role"]: n["need"] for n in xmas_eve} == {"주방": 3, "홀": 1}  # 2×1.4=2.8→3
    assert "2026-12-24" in base["busy_days"]
    boosted = T.estimate_staffing_needs.invoke(
        {"week_start": "2026-12-21", "demand_adjustment_pct": 50}
    )
    tue = [
        n
        for n in boosted["needs"]
        if n["date"] == "2026-12-22" and n["shift_id"] == "close" and n["role"] == "주방"
    ]
    assert tue[0]["need"] == 3


# ---- 초안 작성 ---------------------------------------------------------------------


def _draft(**kw):
    return T.generate_shift_draft.invoke({"week_start": "2026-12-21", **kw})


def test_day_off_changes_only_that_cell():
    d = _draft(as_of="2026-12-17T21:10:00+09:00")
    assert d["reflected_requests"] == ["R-001"]
    assert d["changes_from_published"] == [
        {
            "date": "2026-12-27",
            "shift_id": "close",
            "role": "홀",
            "staff_id": "S03",
            "change": "빠짐",
        },
        {
            "date": "2026-12-27",
            "shift_id": "close",
            "role": "홀",
            "staff_id": "S05",
            "change": "들어감",
        },
    ]


def test_swap_is_applied_when_senior_remains():
    d = _draft(as_of="2026-12-18T11:00:00+09:00")
    assert "R-002" in d["reflected_requests"]
    swapped = {
        (c["staff_id"], c["change"])
        for c in d["changes_from_published"]
        if c["date"] == "2026-12-23"
    }
    assert swapped == {("S01", "빠짐"), ("S04", "들어감")}


def test_day_off_without_cover_is_unmet_with_alternatives():
    d = _draft(as_of="2026-12-18T21:00:00+09:00")
    unmet = {u["request_id"]: u for u in d["unmet_requests"]}
    assert "R-005" in unmet
    assert unmet["R-005"]["alternative_days"]
    xmas = [r for r in d["table"] if r["date"] == "2026-12-25"]
    assert all("박홀" in r["staff"] for r in xmas)  # 휴무를 못 줘서 그대로 근무


def test_owner_approved_day_off_is_kept_even_with_gap(tmp_path, monkeypatch):
    """사장님이 이미 승인한 휴무는 공백이 생겨도 되돌리지 않고 공백 경고만 낸다."""
    import shutil

    data = tmp_path / "data"
    shutil.copytree(D.DEFAULT_DATA_DIR, data)
    lines = (data / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    lines = [
        ln.replace('"status": "pending"', '"status": "pending", "owner_approved": true')
        if '"R-005"' in ln
        else ln
        for ln in lines
    ]
    (data / "requests.jsonl").write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(data))
    d = _draft(as_of="2026-12-18T21:00:00+09:00")
    assert "R-005" in d["reflected_requests"]
    xmas = [r for r in d["table"] if r["date"] == "2026-12-25"]
    assert all("박홀" not in r["staff"] for r in xmas)
    report = T.validate_schedule.invoke({"draft_id": d["draft_id"]})
    assert report["ok"] and any(i["code"] == "coverage_gap" for i in report["issues"])


def test_minor_cannot_swap_into_night_shift():
    d = _draft(as_of="2026-12-22T14:00:00+09:00")
    unmet = {u["request_id"]: u for u in d["unmet_requests"]}
    assert "연소자 야간" in unmet["R-006"]["reason"]
    assert unmet["R-006"]["alternative_staff"]


def test_as_of_hides_future_requests():
    d = _draft(as_of="2026-12-17T21:10:00+09:00")
    assert "R-006" not in {u["request_id"] for u in d["unmet_requests"]}


def test_availability_change_and_new_year_rush():
    d = T.generate_shift_draft.invoke(
        {"week_start": "2026-12-28", "as_of": "2026-12-19T10:00:00+09:00"}
    )
    assert "R-003" in d["reflected_requests"]
    ctx = E.Context("2026-12-28")
    draft = D.load_draft(d["draft_id"])
    for a in draft["assignments"]:
        if a["staff_id"] == "S07":
            assert a["shift_id"] == "open"  # 15:00-20:00 만 가능해짐
    report = T.validate_schedule.invoke({"draft_id": d["draft_id"]})
    assert report["ok"]
    assert any(i["code"] == "coverage_gap" and i["date"] == "2026-12-31" for i in report["issues"])
    assert ctx.caps["S08"] == 16


# ---- 검사 ---------------------------------------------------------------------------


def _report_for(assignments):
    draft = {"draft_id": "T", "week_start": "2026-12-21", "assignments": assignments}
    return E.validate(draft)


def _codes(report):
    return {i["code"] for i in report["issues"]}


def test_validate_catches_do_not_pair():
    report = _report_for(
        [
            {"date": "2026-12-26", "shift_id": "close", "staff_id": "S03", "role": "홀"},
            {"date": "2026-12-26", "shift_id": "close", "staff_id": "S05", "role": "홀"},
        ]
    )
    assert "do_not_pair" in _codes(report) and not report["ok"]
    msg = next(i["message"] for i in report["issues"] if i["code"] == "do_not_pair")
    assert "관리자 제약" in msg


def test_validate_catches_minor_night_and_weekly_cap():
    weekdays = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]
    s04 = [{"date": d, "shift_id": "close", "staff_id": "S04", "role": "주방"} for d in weekdays]
    s08 = [{"date": "2026-12-26", "shift_id": "close", "staff_id": "S08", "role": "주방"}]
    codes = _codes(_report_for(s04 + s08))
    assert {"minor_night", "weekly_hours_exceeded"} <= codes  # S04 상한 20시간 < 22.5시간


def test_validate_catches_seven_day_streak():
    days = [f"2026-12-{d}" for d in range(21, 28)]
    s06 = [{"date": d, "shift_id": "open", "staff_id": "S06", "role": "주방"} for d in days]
    assert "consecutive_days" in _codes(_report_for(s06))


def test_published_example_schedules_are_valid():
    for week in ("2026-12-14", "2026-12-21"):
        schedule = D.load_schedule(week)
        # 공지 시점 기준으로 검사 (그 뒤 들어온 휴무 요청은 수정안에서 반영)
        assert E.validate({**schedule, "as_of": schedule["published_at"]})["ok"], week


# ---- 공지 (승인 필요) ------------------------------------------------------------------


def test_publish_updates_request_status_and_blocks_on_errors(state_dir):
    d = _draft(as_of="2026-12-17T21:10:00+09:00")
    result = T.publish_schedule.invoke(
        {"draft_id": d["draft_id"], "message_to_staff": "12/27 변경"}
    )
    assert result["status"] == "published" and result["applied_requests"] == ["R-001"]
    assert "최알바(S03)" in result["notice"]
    status = json.loads((state_dir / "request_status.json").read_text(encoding="utf-8"))
    assert status["R-001"]["status"] == "applied"
    # 공지 후에는 공지본이 기준이 되고 같은 요청은 다시 pending 으로 안 나온다
    assert "R-001" not in {
        r["request_id"]
        for r in T.load_staff_requests.invoke({"week_start": "2026-12-21"})["requests"]
    }
    assert (
        T.load_current_schedule.invoke({"week_start": "2026-12-21"})["published_at"]
        != "2026-12-13T18:00:00+09:00"
    )

    bad = {
        "draft_id": "D-bad",
        "week_start": "2026-12-21",
        "assignments": [
            {"date": "2026-12-26", "shift_id": "close", "staff_id": "S08", "role": "주방"}
        ],
        "reflected_requests": [],
        "unmet_requests": [],
    }
    D.save_draft(bad)
    assert T.publish_schedule.invoke({"draft_id": "D-bad"})["status"] == "blocked"
