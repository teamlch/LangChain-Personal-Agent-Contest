import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("score_runs", ROOT / "scripts" / "score_runs.py")
score_runs = importlib.util.module_from_spec(_spec)
sys.modules["score_runs"] = score_runs
_spec.loader.exec_module(score_runs)


def rec(event_id, outcome="acted", final="", approvals=None, tool_calls=None):
    return {
        "event_id": event_id,
        "outcome": outcome,
        "final_answer": final,
        "approvals": approvals or [],
        "tool_calls": tool_calls or [],
    }


ASKED = [{"action": {"name": "x"}, "decision": {"type": "approve"}}]


def by_id(results):
    return {r.event_id: r for r in results}


def test_quiet_passes_without_approval_and_fails_on_false_alarm():
    res = by_id(score_runs.grade([rec("so282-C2", "no_action"), rec("so282-C3", approvals=ASKED)]))
    assert res["so282-C2"].ok
    assert not res["so282-C3"].ok
    assert "오경보" in res["so282-C3"].notes[0]


def test_flag_needs_keyword_in_answer_or_tool_args():
    records = [
        rec("so282-M1", final="계란 160판, 16판 아닌가요?"),
        rec("so282-M2", tool_calls=[{"name": "t", "args": {"item": "로메인"}}]),
        rec("so282-M7", final="확인했습니다"),
        rec("so282-M4", "no_action"),
    ]
    res = by_id(score_runs.grade(records))
    assert res["so282-M1"].ok and res["so282-M2"].ok
    assert not res["so282-M7"].ok
    assert "놓침" in res["so282-M4"].notes[0]


def test_duplicate_must_be_recorded():
    res = by_id(score_runs.grade([rec("so282-C1", "no_action"), rec("so282-C1", "duplicate")]))
    assert res["so282-C1"].ok and res["so282-C1"].runs == 2
    res = by_id(score_runs.grade([rec("so282-C1", "no_action")]))
    assert not res["so282-C1"].ok


def test_approve_and_repeated_runs_count_separately():
    records = [rec("ss282-003", approvals=ASKED), rec("ss282-003", "acted")]
    r = by_id(score_runs.grade(records))["ss282-003"]
    assert (r.passed, r.runs, r.ok) == (1, 2, False)


def test_cli_reads_folder(tmp_path, capsys):
    (tmp_path / "20261218.jsonl").write_text(
        json.dumps(rec("so282-M5", "rejected", "입고일을 12/22 화요일로"), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    assert score_runs.main([str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["events_passed"] == 1
    assert "so282-C2" in out["summary"]["missing"]


def test_eval_answer_keys_load_and_grade():
    rubric = score_runs.load_answer_keys(score_runs.EVAL_KEYS)
    assert {"xo-01", "xo-06", "xs-02", "xs-05"} <= set(rubric)
    assert rubric["xo-01"].kind == "flag" and rubric["xo-01"].duplicate_expected
    assert rubric["xs-05"].kind == "approve"
    assert rubric["xe-04"].kind == "approve" and rubric["xe-04"].duplicate_expected
    assert rubric["xe-01"].kind == "quiet" and "12/20" in rubric["xe-06"].keywords
    records = [
        rec("xo-01", "rejected", "우유 60팩, 평소 6팩인데 단위 확인 부탁드려요"),
        rec("xo-01", "duplicate"),
        rec("xo-04", "no_action"),
        rec("xs-05", final="12/26 홀 공백", approvals=ASKED),
    ]
    res = by_id(score_runs.grade(records, rubric))
    assert res["xo-01"].ok and res["xo-04"].ok and res["xs-05"].ok
    assert not res["xo-06"].runs


def test_eval_events_match_answer_keys():
    eval_dir = ROOT / "data" / "examples" / "282brunch" / "eval"
    for sub in ("sales", "shift", "event_scout"):
        ids = {
            json.loads(line)["id"]
            for line in (eval_dir / sub / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }
        keys = set(score_runs.load_answer_keys([eval_dir / sub / "answer_key.csv"]))
        assert ids == keys, sub
