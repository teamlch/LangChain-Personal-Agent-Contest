"""심사위원용 데모 하루 재생기 — 시나리오 JSON 을 실제 모델로 돌리고 사장님 결정까지 대본대로 넣는다.

`restaurant-agent replay --auto-approve y|n` 은 모든 승인에 같은 답만 줄 수 있다.
데모에서는 "이건 승인, 이건 거절하면서 한마디" 처럼 장면마다 사장님 결정이 달라야 하므로
화면(web/api.py)의 승인 흐름과 같은 순서를 코드로 따라 한다.

    uv run python scripts/demo_day.py data/examples/282brunch/demo_day/scenario.json --out runs/demo_day

시나리오 한 단계
    {"scene": "S3", "title": "...", "say": "영상 자막", "expect": "acted|no_action|quiet|rejected|duplicate",
     "event": {...이벤트 JSONL 한 줄과 같은 형식...},
     "decisions": ["y"] | ["n"] | [{"reject": "거절 사유", "note": "사장님 한마디(기억됨)"}],
     "profile": "다른 프로필로 돌릴 때 경로 (선택)"}
시나리오에 "follow_handoffs": true 가 있으면, 동네 일정 담당이 발주·근무표 담당에게 넘긴 일
(state/runs/inbox.jsonl)도 화면의 자동 실행기처럼 바로 이어서 처리한다.
decisions 가 승인 요청 수보다 짧으면 마지막 값을 되풀이한다. 없으면 모두 승인.

결과
- <out>/runs.jsonl : 실행 기록 (runs/*.jsonl 과 같은 형식 + scene·title·seconds)
- <out>/summary.md : 장면별 결과·걸린 시간·승인 요청 문장 (영상·설명서용)
- <out>/state/     : 이 실행의 발주 장부·캘린더·근무표·사장님 말·알림·받은편지함. 사장님 화면(serve)과 섞이지 않음
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

from restaurant_agent.core.agent import build_agent
from restaurant_agent.core.config import Settings
from restaurant_agent.core.events import Event
from restaurant_agent.core.notify import from_text
from restaurant_agent.core.profile import (
    OwnerProfile,
    add_owner_note,
    load_owner_notes,
    owner_notes_path,
)
from restaurant_agent.core.runlog import RunRecord
from restaurant_agent.core.runner import APPROVE, EventRun, reject


def _decide(spec: Any) -> tuple[dict[str, str], str]:
    """대본의 결정 1개 → (core 결정, 기억할 사장님 말)."""
    if spec in ("y", True, None):
        return APPROVE, ""
    if spec in ("n", False):
        return reject(), ""
    note = str(spec.get("note", "")).strip()
    message = spec.get("reject", "사장님이 승인을 거절했습니다.")
    if note:
        message = f"{message} 사장님 말: {note}"
    return reject(message), note


def _request_line(req: dict[str, Any]) -> str:
    args = json.dumps(req.get("args", {}), ensure_ascii=False)
    return f"{req.get('name', '?')} {args[:200]}"


def _meets(expect: str, outcome: str, requests: list[str]) -> bool:
    """quiet = 승인 요청을 만들지 않음 (문제 없다는 한 줄 보고는 괜찮음). 나머지는 결과 종류가 같아야 함."""
    if not expect:
        return True
    if expect == "quiet":
        return outcome in ("no_action", "acted") and not requests
    return expect == outcome


def _stamp_note(text: str, at: str) -> None:
    """기억한 말의 시각을 재생 중인 이벤트 시각으로 맞춘다 (실제 시계로 적히면 '12/16에 하신 말' 처럼 어긋남)."""
    path = owner_notes_path()
    notes = json.loads(path.read_text(encoding="utf-8"))
    for n in notes:
        if n.get("text") == " ".join(text.split()):
            n["at"] = at
    path.write_text(json.dumps(notes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


FEATURE_KO = {"sales_ordering": "발주", "shift_scheduler": "근무표"}


def _handed_off(inbox: Path, read: int, after: dict[str, Any]) -> list[dict[str, Any]]:
    """받은편지함에 새로 들어온 넘긴 일 → 시나리오 단계. 시각은 넘긴 장면의 1분 뒤로 맞춘다."""
    if not inbox.exists():
        return []
    at = Event.model_validate(after["event"]).occurred_at + timedelta(minutes=1)
    steps = []
    for line in inbox.read_text(encoding="utf-8").splitlines()[read:]:
        raw = json.loads(line)
        to = raw["type"].split(".")[0]
        steps.append(
            {
                "scene": f"{after['scene']} → {FEATURE_KO.get(to, to)}",
                "title": raw.get("title") or raw["type"],
                "event": {
                    "id": raw["id"],
                    "type": raw["type"],
                    "occurred_at": at.isoformat(),
                    "payload": raw["payload"],
                },
            }
        )
    return steps


def _use_own_state(state: Path, *, fresh: bool) -> None:
    """발주 장부·캘린더·근무표·사장님 말·알림·받은편지함을 <out>/state 에만 쓴다.

    .env 의 경로를 그대로 쓰면 사장님 화면(restaurant-agent serve)과 장부를 같이 써서,
    시연 뒤 화면에서 같은 일을 넣으면 '이미 발주함'으로 보고 판단이 달라진다.
    장면 전체를 돌릴 때는 빈 상태에서 시작해 몇 번을 돌려도 결과가 같다.
    """
    state = state.resolve()
    if fresh and state.exists():
        shutil.rmtree(state)
    state.mkdir(parents=True, exist_ok=True)
    for key, sub in {
        "ORDER_DRAFTS_DIR": "order_drafts",
        "CALENDAR_PATH": "calendar.json",
        "OWNER_NOTES_PATH": "owner_notes.json",
        "SHIFT_SCHEDULER_STATE_DIR": "shift",
        "STORE_TWIN_STATE_DIR": "twin",
        "SEARCH_USAGE_LOG": "search.log",
        "RUNS_DIR": "runs",  # 사장님 알림, 다른 기능에 넘기는 일(받은편지함)
    }.items():
        os.environ[key] = str(state / sub)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario")
    ap.add_argument("--out", default="runs/demo_day")
    ap.add_argument("--only", nargs="*", help="이 장면만 (예: S1 S3)")
    args = ap.parse_args()

    settings = Settings.load()
    scenario = json.loads(Path(args.scenario).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    runs_path = out / "runs.jsonl"
    _use_own_state(out / "state", fresh=not args.only)

    agents: dict[tuple[str, int], Any] = {}
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    queue = list(scenario["steps"])
    inbox = Path(os.environ["RUNS_DIR"]) / "inbox.jsonl"
    while queue:
        step = queue.pop(0)
        if args.only and step["scene"] not in args.only:
            continue
        event = Event.model_validate(step["event"])
        # 동네 일정(기능 2)은 '오늘' 기준으로 영향을 계산하므로, 언제 돌려도 같은 결과가 나오게 장면 날짜로 고정
        os.environ["AGENT_TODAY"] = event.occurred_at.date().isoformat()
        profile_path = Path(step.get("profile") or settings.profile_path)
        print(f"\n=== {step['scene']} {step['title']} ({event.type} / {event.id}) ===", flush=True)
        t0 = time.monotonic()
        inbox_read = len(inbox.read_text(encoding="utf-8").splitlines()) if inbox.exists() else 0
        requests: list[str] = []
        notes: list[str] = []
        if event.id in seen:
            record = RunRecord(
                event.id,
                event.type,
                "-",
                "duplicate",
                "중복 이벤트, 처리 생략",
                occurred_at=event.occurred_at.isoformat(),
            )
        else:
            seen.add(event.id)
            # 사장님 말이 늘면 프롬프트가 바뀌므로 에이전트를 다시 만든다 (화면과 같음)
            key = (str(profile_path), len(load_owner_notes()))
            if key not in agents:
                profile = OwnerProfile.load(profile_path)
                agents[key] = (build_agent(profile, model=settings.model), profile)
            agent, profile = agents[key]
            run = EventRun(agent, event, store_name=profile.restaurant_name)
            plan = list(step.get("decisions") or ["y"])
            pending = run.start()
            while pending:
                decisions = []
                for req in pending:
                    requests.append(_request_line(req))
                    spec = plan.pop(0) if len(plan) > 1 else plan[0]
                    decision, note = _decide(spec)
                    if note and note not in notes:
                        add_owner_note(note, about=step["title"][:40])
                        _stamp_note(note, event.occurred_at.isoformat())
                        notes.append(note)
                    decisions.append(decision)
                    print(
                        f"  승인 요청 → {decision['type']}: {_request_line(req)[:120]}", flush=True
                    )
                pending = run.resume(decisions)
            record = run.record()
            if scenario.get("follow_handoffs"):
                queue[:0] = _handed_off(inbox, inbox_read, step)
        seconds = round(time.monotonic() - t0, 1)
        row = asdict(record) | {
            "scene": step["scene"],
            "title": step["title"],
            "seconds": seconds,
            "expect": step.get("expect", ""),
            "profile": str(profile_path),
        }
        with runs_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        ok = _meets(step.get("expect", ""), record.outcome, requests)
        print(f"→ {record.outcome} ({seconds}s){'' if ok else '  ※ 기대: ' + step['expect']}")
        print("  " + (record.final_answer or "")[:400].replace("\n", "\n  "), flush=True)
        rows.append(
            {
                "scene": step["scene"],
                "title": step["title"],
                "say": step.get("say", ""),
                "outcome": record.outcome,
                "expect": step.get("expect", ""),
                "ok": ok,
                "seconds": seconds,
                "headline": from_text(record.final_answer).headline()
                if record.final_answer
                else "",
                "requests": requests,
                "notes": notes,
                "tools": [c.get("name") for c in record.tool_calls],
                "deliverables": [d.get("title", "") for d in record.deliverables],
            }
        )

    lines = [f"# {scenario.get('title', '데모')}", "", f"모델: `{settings.model}`", ""]
    lines += ["| 장면 | 상황 | 결과 | 기대 | 걸린 시간 | 도구 수 |", "|---|---|---|---|---|---|"]
    for r in rows:
        mark = "OK" if r["ok"] else "다름"
        lines.append(
            f"| {r['scene']} | {r['title']} | {r['outcome']} | {r['expect']} {mark} "
            f"| {r['seconds']}초 | {len(r['tools'])} |"
        )
    for r in rows:
        lines += [
            "",
            f"## {r['scene']} {r['title']}",
            "",
            f"- 결과: {r['outcome']} — {r['headline']}",
        ]
        lines += [f"- 승인 요청: {q}" for q in r["requests"]]
        lines += [f"- 사장님 한마디(기억): {n}" for n in r["notes"]]
        if r["deliverables"]:
            lines.append(f"- 결과물: {', '.join(r['deliverables'])}")
        lines.append(f"- 도구 순서: {' → '.join(r['tools'][:25])}")
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n기록: {runs_path}\n요약: {out / 'summary.md'}")


if __name__ == "__main__":
    main()
