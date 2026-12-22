"""제출본 재현 점검 — API 키·인터넷 없이 3분 안에 끝납니다.

심사위원이나 팀원이 저장소를 받은 그대로 다음을 확인합니다.

1. 제출 실행 기록(runs/submitted)에 요강 필수 네 종류(행동·침묵·승인 거절·중복)가 있는지
2. 기록을 정답지로 다시 채점해 설명서 숫자와 같은지
3. 저장소에 API 키처럼 생긴 문자열이 없는지
4. (기본) 단위 테스트 전체 — `--skip-tests` 로 뺄 수 있음

    uv run python scripts/verify_submission.py
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUBMITTED = ROOT / "runs" / "submitted"

# 설명서·README 에 적은 숫자. 기록을 다시 돌려 바꾸면 여기도 같이 고친다.
EXPECTED_SCORES = {
    "benchmark/rerun_1217_night": (37, 35),
    "week/runs.jsonl": (21, 20),
}
REQUIRED_OUTCOMES = {
    "acted": "행동",
    "no_action": "침묵·보류",
    "rejected": "승인 거절",
    "duplicate": "중복",
}
SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"sk-(proj-)?[A-Za-z0-9]{32,}"),
    re.compile(r"lsv2_[a-z]{2}_[A-Za-z0-9]{20,}"),
    re.compile(r"tvly-[A-Za-z0-9]{20,}"),
]


def check_outcomes() -> tuple[bool, str]:
    counts: collections.Counter[str] = collections.Counter()
    for path in SUBMITTED.rglob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                counts[json.loads(line).get("outcome", "?")] += 1
    missing = [label for key, label in REQUIRED_OUTCOMES.items() if not counts[key]]
    detail = ", ".join(f"{REQUIRED_OUTCOMES.get(k, k)} {v}" for k, v in counts.most_common())
    return not missing, detail + (f" / 없음: {', '.join(missing)}" if missing else "")


def score(rel: str) -> tuple[int, int]:
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "score_runs.py"), str(SUBMITTED / rel), "--json"],
        capture_output=True,
        text=True,
        check=True,
        cwd=ROOT,
    )
    summary = json.loads(out.stdout)["summary"]
    return summary["events_graded"], summary["events_passed"]


def check_scores() -> list[tuple[str, bool, str]]:
    rows = []
    for rel, (graded, passed) in EXPECTED_SCORES.items():
        if not (SUBMITTED / rel).exists():
            rows.append((f"채점 {rel}", False, "기록 파일 없음"))
            continue
        got = score(rel)
        rows.append(
            (
                f"채점 {rel}",
                got == (graded, passed),
                f"{got[0]}건 중 {got[1]}건 통과 (설명서 {graded}건 중 {passed}건)",
            )
        )
    return rows


def _submitted_files() -> list[str]:
    """저장소에 올라간 파일. ZIP 으로 받아 git 정보가 없으면 폴더를 직접 훑는다 (설치물·개인 .env 제외)."""
    if (ROOT / ".git").exists():
        out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True, cwd=ROOT)
        return [name for name in out.stdout.decode().split("\0") if name]
    skip = {".venv", "node_modules", ".next", "__pycache__", ".ruff_cache", ".pytest_cache", ".env"}
    paths = (p.relative_to(ROOT) for p in ROOT.rglob("*") if p.is_file())
    return [str(p) for p in paths if not skip.intersection(p.parts)]


def check_secrets() -> tuple[bool, str]:
    files = _submitted_files()
    hits = []
    for name in files:
        path = ROOT / name
        if not path.is_file() or path.stat().st_size > 5_000_000:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(p.search(text) for p in SECRET_PATTERNS):
            hits.append(name)
    return not hits, f"{len(files)}개 파일 확인" + (f" / 의심: {', '.join(hits)}" if hits else "")


def run_tests() -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    last = (proc.stdout.strip().splitlines() or ["(출력 없음)"])[-1]
    return proc.returncode == 0, last


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-tests", action="store_true", help="단위 테스트를 건너뜀")
    args = parser.parse_args()

    rows: list[tuple[str, bool, str]] = []
    ok, detail = check_outcomes()
    rows.append(("요강 필수 네 종류 기록", ok, detail))
    rows.extend(check_scores())
    ok, detail = check_secrets()
    rows.append(("API 키 노출 없음", ok, detail))
    if not args.skip_tests:
        ok, detail = run_tests()
        rows.append(("단위 테스트 (키 불필요)", ok, detail))

    print("| 점검 | 결과 | 내용 |\n| --- | --- | --- |")
    for name, ok, detail in rows:
        print(f"| {name} | {'통과' if ok else '실패'} | {detail} |")
    failed = [name for name, ok, _ in rows if not ok]
    print(
        f"\n{len(rows) - len(failed)}/{len(rows)} 통과"
        + (f" — 실패: {', '.join(failed)}" if failed else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
