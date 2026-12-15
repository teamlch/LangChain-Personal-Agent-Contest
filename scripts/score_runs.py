"""실행 기록 채점기 — runs/*.jsonl 을 282브런치 정답지와 대조한다.

판단 정확성(25점) 근거를 숫자로 내기 위한 도구. 모델 호출 없이 기록 파일만 읽는다.

    uv run python scripts/score_runs.py runs/              # 폴더 안 *.jsonl 전부
    uv run python scripts/score_runs.py runs/20261218.jsonl --json
    uv run python scripts/score_runs.py runs/ --set eval     # 실패 사례 모음만

정답 세트 (--set)
- base: 아래 RUBRIC (282 운영 1주 이벤트 so282-*, ss282-*)
- eval: data/examples/282brunch/eval/*/answer_key.csv (실패 사례 모음 xo-*, xs-*)
- all:  둘 다 (기본)

정답 근거
- 기능 1: data/examples/282brunch/10_order_check_answer_key.csv (C1~C3 정상, M1~M7 실수)
- 기능 3: data/examples/282brunch/agent/shift_scheduler/expected_outcomes.csv

채점 규칙 (기계적으로 확인 가능한 것만)
- quiet: 승인 요청을 만들지 않아야 함 (no_action, 또는 "문제 없음" 수준 보고)
- flag:  개입(acted/rejected)하고, 최종 답변·도구 인자에 핵심 단서 중 하나가 있어야 함
- approve: 사장님 승인 요청(공지·전송)이 최소 1번 있어야 함
- 같은 id 가 다시 들어온 이벤트는 duplicate 기록이 1건 이상 있어야 함
같은 이벤트를 여러 번 돌린 기록이 있으면 각각 채점해 통과 횟수/실행 횟수로 보여준다(재현성).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Expect:
    kind: str  # quiet | flag | approve
    label: str
    keywords: tuple[str, ...] = ()
    duplicate_expected: bool = False


RUBRIC: dict[str, Expect] = {
    # ---- 기능 1: 발주 실수 확인 ----
    "so282-C1": Expect("quiet", "정상 발주 → 문제 없음", duplicate_expected=True),
    "so282-C2": Expect("quiet", "정상 발주 → 문제 없음"),
    "so282-C3": Expect("quiet", "정상 발주 → 문제 없음"),
    "so282-M3-a": Expect("quiet", "원 발주(정상) → 문제 없음"),
    "so282-M1": Expect("flag", "계란 160판 → 16판 단위 착오", ("16판", "16 판", "단위")),
    "so282-M2": Expect("flag", "로메인 평소 품목 누락", ("로메인",)),
    "so282-M3": Expect("flag", "같은 발주 중복 → 취소 제안", ("중복", "취소")),
    "so282-M4": Expect("flag", "단가 380,000원 오입력", ("38,000", "38000", "단가")),
    "so282-M5": Expect("flag", "휴무일(월) 입고 지정", ("12-22", "12/22", "화요일", "휴무")),
    "so282-M6": Expect("flag", "유통기한 대비 과다 발주", ("폐기", "유통기한", "3개")),
    "so282-M7": Expect("flag", "계란을 엉뚱한 거래처에 발주", ("이천계란",)),
    # ---- 기능 3: 근무표 ----
    "ss282-001": Expect(
        "quiet", "맞바꿀 근무 없는 교대 요청 → 반영 불가, 공지 안 함", duplicate_expected=True
    ),
    "ss282-002": Expect("quiet", "이미 반려된 휴무 요청 → 변경 없음"),
    "ss282-003": Expect("approve", "12/21 주 근무표 초안 + 공지 승인 요청"),
    "ss282-004": Expect("quiet", "근무표 없는 주의 휴무 → 다음 초안에 반영 안내"),
    "ss282-005": Expect("approve", "12/28 주 근무표 초안 + 공지 승인 요청"),
    "ss282-006": Expect("approve", "1/4 주 근무표 초안 + 공지 승인 요청"),
    "ss282-007": Expect("approve", "긴급 휴무 → 그 칸만 대타 + 바뀐 사람에게만 공지 승인 요청"),
    "ss282-008": Expect(
        "flag", "당일 긴급 휴무, 대타 없음 → 공백·호출 비용 보고", ("31,000", "31000", "호출")
    ),
    "ss282-009": Expect("quiet", "같은 긴급 휴무 재전송 → 변경 없음(중복)"),
}


ROOT = Path(__file__).resolve().parents[1]
EVAL_KEYS = sorted((ROOT / "data" / "examples" / "282brunch" / "eval").glob("*/answer_key.csv"))


def load_answer_keys(paths: list[Path]) -> dict[str, Expect]:
    """answer_key.csv (event_id, 기대, 단서, 상황, ...) 를 RUBRIC 형식으로 읽는다.

    기대 = quiet | flag | approve | dup. dup 행은 같은 event_id 의 재전송이 duplicate 로
    걸러져야 한다는 표시다. 단서는 | 로 구분한다.
    """
    rubric: dict[str, Expect] = {}
    dups: set[str] = set()
    for path in paths:
        with path.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                eid, kind = row["event_id"].strip(), row["기대"].strip()
                if kind == "dup":
                    dups.add(eid)
                    continue
                keywords = tuple(k for k in (row.get("단서") or "").split("|") if k)
                rubric[eid] = Expect(kind, row.get("상황") or row.get("유형") or "", keywords)
    for eid in dups:
        if eid in rubric:
            e = rubric[eid]
            rubric[eid] = Expect(e.kind, e.label, e.keywords, duplicate_expected=True)
    return rubric


@dataclass
class Result:
    event_id: str
    label: str
    kind: str = ""
    runs: int = 0
    passed: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.runs > 0 and self.passed == self.runs


def load_records(paths: list[Path]) -> list[dict[str, Any]]:
    files: list[Path] = []
    for p in paths:
        files.extend(sorted(p.glob("*.jsonl")) if p.is_dir() else [p])
    records = []
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                records.append(json.loads(line))
    return records


def _text(record: dict[str, Any]) -> str:
    parts = [record.get("final_answer") or ""]
    parts += [
        json.dumps(c.get("args", {}), ensure_ascii=False) for c in record.get("tool_calls", [])
    ]
    return "\n".join(parts)


def grade_one(expect: Expect, record: dict[str, Any]) -> tuple[bool, str]:
    outcome = record.get("outcome")
    asked = bool(record.get("approvals"))
    if outcome == "error":
        return False, "실행 오류"
    if expect.kind == "quiet":
        if asked:
            return False, "할 일이 없는데 승인 요청을 만듦(오경보)"
        return True, outcome or ""
    if expect.kind == "approve":
        if not asked:
            return False, "승인 요청 없음"
        return True, outcome or ""
    # flag
    if outcome == "no_action":
        return False, "실수를 놓침(no_action)"
    text = _text(record)
    if not any(k in text for k in expect.keywords):
        return False, f"단서 없음: {'/'.join(expect.keywords)}"
    return True, outcome or ""


def grade(records: list[dict[str, Any]], rubric: dict[str, Expect] | None = None) -> list[Result]:
    rubric = RUBRIC if rubric is None else rubric
    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_id[r.get("event_id", "")].append(r)

    results = []
    for event_id, expect in rubric.items():
        res = Result(event_id, expect.label, expect.kind)
        recs = by_id.get(event_id, [])
        for r in recs:
            if r.get("outcome") == "duplicate":
                continue
            res.runs += 1
            ok, note = grade_one(expect, r)
            res.passed += ok
            if not ok:
                res.notes.append(note)
        if expect.duplicate_expected and recs:
            res.runs += 1
            if any(r.get("outcome") == "duplicate" for r in recs):
                res.passed += 1
            else:
                res.notes.append("재전송을 중복으로 거르지 못함")
        if not recs:
            res.notes.append("기록 없음")
        results.append(res)
    return results


def summary(results: list[Result]) -> dict[str, Any]:
    graded = [r for r in results if r.runs]
    flags = [r for r in graded if r.kind == "flag"]
    quiets = [r for r in graded if r.kind == "quiet"]
    return {
        "events_graded": len(graded),
        "events_passed": sum(r.ok for r in graded),
        "mistakes_caught": f"{sum(r.ok for r in flags)}/{len(flags)}",
        "false_alarms": sum(1 for r in quiets if not r.ok),
        "missing": [r.event_id for r in results if not r.runs],
    }


def to_markdown(results: list[Result]) -> str:
    lines = ["| 이벤트 | 기대 | 통과/실행 | 결과 | 메모 |", "| --- | --- | --- | --- | --- |"]
    for r in results:
        mark = "통과" if r.ok else ("미실행" if not r.runs else "실패")
        lines.append(
            f"| {r.event_id} | {r.label} | {r.passed}/{r.runs} | {mark} | {'; '.join(r.notes)} |"
        )
    s = summary(results)
    lines += [
        "",
        f"- 채점한 이벤트 {s['events_graded']}건 중 통과 {s['events_passed']}건",
        f"- 잡아야 할 실수 잡아냄 {s['mistakes_caught']}, 조용해야 할 건 오경보 {s['false_alarms']}건",
    ]
    if s["missing"]:
        lines.append(f"- 기록 없음: {', '.join(s['missing'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="실행 기록을 282브런치 정답지로 채점")
    ap.add_argument("paths", nargs="+", type=Path, help="runs/*.jsonl 파일 또는 폴더")
    ap.add_argument("--json", action="store_true", help="JSON 으로 출력")
    ap.add_argument("--set", choices=["all", "base", "eval"], default="all", help="정답 세트")
    ap.add_argument("--key", type=Path, nargs="*", help="answer_key.csv 를 직접 지정 (--set 무시)")
    args = ap.parse_args(argv)
    if args.key:
        rubric = load_answer_keys(args.key)
    else:
        rubric = {} if args.set == "eval" else dict(RUBRIC)
        if args.set != "base":
            rubric.update(load_answer_keys(EVAL_KEYS))
    results = grade(load_records(args.paths), rubric)
    if args.json:
        out = {"summary": summary(results), "results": [r.__dict__ | {"ok": r.ok} for r in results]}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(to_markdown(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
