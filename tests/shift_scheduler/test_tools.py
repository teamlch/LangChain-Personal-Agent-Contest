"""기능 3 테스트. 모델 호출 없이 도구·엔진 단위로 검증한다.

예제 데이터(data/examples/shift_scheduler)는 읽기만 하고, 초안·공지 상태는 tmp 폴더에 쓴다.
"""

import json

import pytest

from restaurant_agent.features.shift_scheduler import FEATURE
from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E
from restaurant_agent.features.shift_scheduler import tools as T

BRUNCH = D.PROJECT_ROOT / "data" / "examples" / "282brunch" / "agent" / "shift_scheduler"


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


# ---- 계약시간 상한 · 겸직 · 호출 제안 · 운영 방침 -------------------------------------


def _copy_data(tmp_path, monkeypatch):
    import shutil

    data = tmp_path / "data"
    shutil.copytree(D.DEFAULT_DATA_DIR, data)
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(data))
    return data


def test_contract_hours_are_a_cap_not_topped_up():
    """계약 주당시간(max_weekly_hours)은 상한: 넘지 않고, 최소시간을 채우려고 근무를 더 붙이지 않는다."""
    d = E.generate_draft("2026-12-21", keep_existing=False)
    assert "contract_top_up" not in d
    assert not any(a.get("start") or a.get("end") for a in d["assignments"])
    v = E.validate(d)
    staff = {s.staff_id: s for s in D.load_staff()}
    for sid, h in v["weekly_hours"].items():
        assert h <= staff[sid].max_weekly_hours
    assert all(i["severity"] == "info" for i in v["issues"] if i["code"] == "below_min_hours")


def test_cross_role_fills_gap_and_is_info_not_error(tmp_path, monkeypatch):
    data = _copy_data(tmp_path, monkeypatch)
    text = (data / "staff.csv").read_text(encoding="utf-8").strip().splitlines()
    text[0] += ",secondary_roles"
    text[1:] = [ln + (",홀" if ln.startswith("S09,") else ",") for ln in text[1:]]
    (data / "staff.csv").write_text("\n".join(text) + "\n", encoding="utf-8")
    d = E.generate_draft("2026-12-21", keep_existing=False)
    assert any("S09" in x and "홀 겸직" in x for x in d["cross_role"])
    v = E.validate(d)
    codes = {i["code"] for i in v["issues"]}
    assert "cross_role" in codes and "role_mismatch" not in codes


def test_call_suggestions_for_remaining_gaps():
    d = E.generate_draft("2026-12-21", keep_existing=False)
    xmas = [c for c in d["call_suggestions"] if c["date"] == "2026-12-25"]
    assert xmas and all(c["gap"] >= 1 and c["estimated_cost_krw"] > 0 for c in xmas)
    assert any("일용직" in c["call"] for c in xmas)
    v = E.validate(d)
    assert len(v["call_suggestions"]) == sum(1 for i in v["issues"] if i["code"] == "coverage_gap")


def test_policy_score_uses_preferences_satisfaction_fairness_pairing(tmp_path, monkeypatch):
    """선호 '불가'·낮은 만족도·최근 주말 근무 많음·궁합 점수가 운영 방침 점수에 반영된다."""
    data = _copy_data(tmp_path, monkeypatch)
    ctx0 = E.Context("2026-12-21")
    sat = "2026-12-26"
    base, _ = E.soft_cost(ctx0, [], "S05", sat, "close", "홀")
    assert base == 0  # 선호 데이터가 없으면 0

    (data / "staff_preferences.csv").write_text(
        "staff_id,open_shift,close_shift,weekend,avoid_roles,max_consecutive_pref,"
        "recent_satisfaction\nS05,가능,가능,불가,,,4\nS03,가능,가능,불가,,,2.5\n",
        encoding="utf-8",
    )
    (data / "fairness_history.csv").write_text(
        "staff_id,weekend_shifts,open_shifts,close_shifts\nS05,8,0,0\nS03,0,0,0\n",
        encoding="utf-8",
    )
    ctx = E.Context("2026-12-21")
    s05, why = E.soft_cost(ctx, [], "S05", sat, "close", "홀")
    assert s05 > 0 and "주말 기피" in why
    # 만족도가 낮은 S03 은 같은 '불가'라도 더 무겁게, 하지만 주말 근무 횟수가 적어 공정성 점수는 낮다
    s03, _ = E.soft_cost(ctx, [], "S03", sat, "close", "홀")
    weekday_s03, _ = E.soft_cost(ctx, [], "S03", "2026-12-23", "close", "홀")
    assert s03 > weekday_s03

    constraints = json.loads((data / "manager_constraints.json").read_text(encoding="utf-8"))
    constraints["pair_scores"] = [["S02", "S05", 2]]
    (data / "manager_constraints.json").write_text(json.dumps(constraints), encoding="utf-8")
    ctx = E.Context("2026-12-21")
    with_buddy = [{"date": sat, "shift_id": "close", "staff_id": "S02", "role": "홀"}]
    alone, _ = E.soft_cost(ctx, [], "S05", sat, "close", "홀")
    together, _ = E.soft_cost(ctx, with_buddy, "S05", sat, "close", "홀")
    assert together < alone


# ---- 공지 승인 보장 (Feature.followups, 이슈 #9) ---------------------------------------


def test_pending_publish_only_for_drafts_of_this_run(state_dir):
    from datetime import UTC, datetime

    from restaurant_agent.features.shift_scheduler.tools import pending_publish

    E.generate_draft("2026-12-28", True, 0.0, None)
    since = datetime.now(UTC)
    assert pending_publish(since) == []  # 실행 전에 만든 초안은 묻지 않는다
    draft = E.generate_draft("2026-12-28", True, 0.0, None)
    [f] = pending_publish(since)
    assert f.name == "publish_schedule"
    assert f.args["draft_id"] == draft["draft_id"]
    assert "12/28~1/3" in f.args["message_to_staff"]
    out = f.execute()
    assert out["status"] == "published"
    assert pending_publish(since) == []  # 공지했으면 다시 묻지 않는다


def test_pending_publish_skips_error_and_unchanged_drafts(state_dir, monkeypatch):
    from datetime import UTC, datetime

    from restaurant_agent.features.shift_scheduler import tools as T

    since = datetime.now(UTC)
    # 공지된 근무표(12/21)에서 바뀐 칸이 없는 초안 → 알릴 것 없음
    draft = E.generate_draft("2026-12-21", True, 0.0, None)
    draft["changes"] = []
    D.save_draft(draft)
    assert T.pending_publish(since) == []
    # 검사 error 가 있으면 공지하지 않는다
    E.generate_draft("2026-12-28", True, 0.0, None)
    monkeypatch.setattr(T.E, "publish_blockers", lambda d: [{"severity": "error"}])
    assert T.pending_publish(since) == []


def test_pending_publish_282_weekly_draft(monkeypatch, state_dir):
    """282 빨리감기: 12/17 '다음 주 근무표 작성' 초안이 미공지로 끝나면 공지 승인 요청이 뜬다."""
    from datetime import UTC, datetime

    from restaurant_agent.features.shift_scheduler.tools import pending_publish

    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH))
    since = datetime.now(UTC)
    E.generate_draft("2026-12-21", True, 0.0, "2026-12-17T10:00:00+09:00")
    [f] = pending_publish(since)
    assert "호출 제안" in f.description


# ---- 공지 뒤 긴급 휴무 (이슈 #9-2) -----------------------------------------------------


@pytest.fixture
def brunch(monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(BRUNCH))


def _keys(assignments):
    return {(a["date"], a["shift_id"], a["role"], a["staff_id"]) for a in assignments}


def test_urgent_absence_covers_only_that_cell(brunch, state_dir):
    before = D.load_schedule("2026-12-14")["assignments"]
    out = T.handle_urgent_absence.invoke(
        {
            "staff_id": "E06",
            "date": "2026-12-17",
            "reason": "몸살",
            "reported_at": "2026-12-16T21:40:00+09:00",
        }
    )
    assert out["status"] == "covered"
    assert {c["staff_id"] for c in out["covers"]} == {"E02"}
    assert out["absence"]["same_day"] is False
    draft = D.load_draft(out["draft_id"])
    assert draft["kind"] == "urgent_absence"
    removed = _keys(before) - _keys(draft["assignments"])
    added = _keys(draft["assignments"]) - _keys(before)
    assert {k[3] for k in removed} == {"E06"} and {k[0] for k in removed} == {"2026-12-17"}
    assert {k[3] for k in added} == {"E02"} and len(added) == len(removed)

    # 공지된 근무표에 원래 있던 error(미반영 휴무)는 긴급 수정안 공지를 막지 않는다
    assert not E.validate(D.load_schedule("2026-12-14"))["ok"]
    assert E.publish_blockers(draft) == []
    pub = T.publish_schedule.invoke({"draft_id": out["draft_id"]})
    assert pub["status"] == "published"
    assert pub["notice"].startswith("[근무 변경]")
    assert "12/17(목) 10:00-15:00 홀" in pub["notice"]
    assert len([x for x in pub["notice"].splitlines() if x.startswith("- ")]) == 2
    assert "몸살" not in pub["notice"]
    assert set(pub["notice_to"]) == {"정유나", "윤서연"}


def test_urgent_absence_no_cover_reports_gap_and_cost(brunch, state_dir):
    out = T.handle_urgent_absence.invoke(
        {"staff_id": "E07", "date": "2026-12-20", "reported_at": "2026-12-20T07:00:00+09:00"}
    )
    assert out["status"] == "no_cover"
    assert "draft_id" not in out  # 공지할 수정안 없음
    [gap] = out["gaps"]
    assert gap["cell"] == "12/20(일) 10:00-13:00 홀"
    assert gap["estimated_cost_krw"] == 31000
    assert gap["owner_fill_in"]["staff_id"] == "E00"
    assert out["absence"]["same_day"] is True
    assert out["absence"]["hours_until_start"] == 3.0


def test_urgent_absence_duplicate_and_edge_cases(brunch, state_dir):
    args = {"staff_id": "E06", "date": "2026-12-17", "reported_at": "2026-12-16T21:40:00+09:00"}
    assert T.handle_urgent_absence.invoke(args)["status"] == "covered"
    again = T.handle_urgent_absence.invoke({**args, "reported_at": "2026-12-16T21:55:00+09:00"})
    assert again["status"] == "duplicate"
    # 그날 근무가 없는 직원
    off = T.handle_urgent_absence.invoke({"staff_id": "E08", "date": "2026-12-16"})
    assert off["status"] == "not_scheduled"
    # 공지된 근무표가 없는 주 → 일반 요청 흐름
    none = T.handle_urgent_absence.invoke({"staff_id": "E06", "date": "2027-02-04"})
    assert none["status"] == "no_published_schedule"


def test_urgent_draft_followup_asks_publish_for_changed_people_only(brunch, state_dir):
    from datetime import UTC, datetime

    since = datetime.now(UTC)
    out = T.handle_urgent_absence.invoke(
        {"staff_id": "E06", "date": "2026-12-17", "reported_at": "2026-12-16T21:40:00+09:00"}
    )
    [f] = T.pending_publish(since)
    assert f.args["draft_id"] == out["draft_id"]
    assert "정유나, 윤서연에게만" in f.description
    assert f.execute()["status"] == "published"


# ---- 직원 요청: 지금 공지하지 않을 때 (실제 실행 오경보 xs-01·xs-02·xs-04·ss282-004) ------------

EVAL_SHIFT = D.PROJECT_ROOT / "data" / "examples" / "282brunch" / "eval" / "shift"


@pytest.mark.parametrize(
    ("data_dir", "request_id", "step"),
    [
        (EVAL_SHIFT, "X-S1b", "wait_for_weekly_draft"),  # 12/21 주 근무표 없음
        (EVAL_SHIFT, "X-S2", "wait_for_weekly_draft"),
        (EVAL_SHIFT, "X-S3", "no_change"),  # 취소된 요청
        (EVAL_SHIFT, "X-S4", "past_date"),  # 12/15 휴무를 12/16에 신청
        (BRUNCH, "R0022", "wait_for_weekly_draft"),  # 1/4 주 근무표 없음
        (BRUNCH, "R0017", "draft_change"),  # 공지된 12/14 주
    ],
)
def test_request_next_step(monkeypatch, data_dir, request_id, step):
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(data_dir))
    r = T.get_staff_request.invoke({"request_id": request_id})
    assert r["next_step"] == step, r["next_step_note"]


def test_same_day_day_off_is_noted(monkeypatch):
    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(EVAL_SHIFT))
    r = T.get_staff_request.invoke({"request_id": "X-S1b"})
    assert "X-S1a" in r["next_step_note"]


def test_held_week_is_not_asked_to_publish(monkeypatch, state_dir):
    """모델이 안내를 어기고 초안을 만들어도, 이번 실행에서 보류한 주는 공지 승인을 다시 묻지 않는다."""
    from datetime import UTC, datetime

    monkeypatch.setenv("SHIFT_SCHEDULER_DATA_DIR", str(EVAL_SHIFT))
    since = datetime.now(UTC)
    T.get_staff_request.invoke({"request_id": "X-S2"})
    E.generate_draft("2026-12-21", True, 0.0, "2026-12-15T22:05:00+09:00")
    assert T.pending_publish(since) == []
    # 다음 실행(주간 근무표 작성)에서는 공지 승인을 묻는다
    later = datetime.now(UTC)
    E.generate_draft("2026-12-21", True, 0.0, "2026-12-17T10:00:00+09:00")
    [f] = T.pending_publish(later)
    assert f.name == "publish_schedule"


_E05_SUNDAY = {"staff_id": "E05", "date": "2026-12-20", "reported_at": "2026-12-19T15:00:00+09:00"}


def test_urgent_absence_may_pick_day_worker_by_default(brunch, state_dir):
    out = T.handle_urgent_absence.invoke(_E05_SUNDAY)
    assert "E10" in {c["staff_id"] for c in out["covers"]}  # 일용직 서준혁
    assert all(c["day_worker"] == (c["staff_id"] == "E10") for c in out["covers"])


def test_urgent_absence_avoid_day_workers(brunch, state_dir):
    """사장님이 '일용직은 부르지 마'라고 했으면 일용직(E10)을 대타로도 넣지 않는다."""
    out = T.handle_urgent_absence.invoke({**_E05_SUNDAY, "avoid_day_workers": True})
    assert "E10" not in {c["staff_id"] for c in out["covers"]}
    assert not any(c["day_worker"] for c in out["covers"])
    for gap in out["gaps"]:
        assert not any("E10" in x for x in gap["ask_if_agreed"])
