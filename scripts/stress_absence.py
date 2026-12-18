"""긴급 결근 스트레스 테스트 — 날짜·직원·연락 시각·사장님 성향 조합 N건을 모델 없이 돌려 규칙 위반을 센다.

기능 3(대타 찾기) → 매장 트윈(놓칠 매출 → 호출 vs 발주 줄이기) → 후속 조치(승인 요청·거절 대안)를
조합마다 빈 상태 폴더에서 처음부터 돌린다. 기능 1 코드는 공개 함수만 읽는다(고치지 않음).

    uv run python scripts/stress_absence.py --n 100 --out runs/stress

결과
- <out>/stress_cases.csv : 조합별 결과와 어긴 규칙
- <out>/stress_report.md : 규칙별 통과 수 한 장 (설명서·발표용)

검사하는 규칙 (하나라도 어기면 그 조합은 실패)
 R1 어떤 조합도 오류로 멈추지 않는다
 R2 결근 처리 결과는 정해진 상태 중 하나 (covered·partially_covered·no_cover·duplicate·...)
 R3 '일용직 부르지 마'면 대타 후보·호출 제안에 일용직이 없고, 트윈도 호출을 권하지 않는다
 R4 놓칠 매출 범위는 0 이상이고 작은 쪽 ≤ 큰 쪽
 R5 호출 권장(call)이면 호출비 < 호출로 지킬 이익
 R6 줄인 발주는 원래 추천보다 많지 않고 음수가 아니며, 아낀 돈도 음수가 아니다
 R7 결근 사유(병명 등)는 거래처·직원에게 가는 문구에 나오지 않는다
 R8 같은 결근이 다시 오면 중복으로 막고, 줄인 발주를 두 번 적용하지 않는다
 R9 호출 후속 조치를 거절하면 줄일 발주가 있을 때 줄인 발주서를 이어서 묻는다
 R10 결근이 취소되면 줄였던 발주를 되돌릴 수 있다
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import tempfile
import traceback
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BRUNCH = ROOT / "data" / "examples" / "282brunch"
PROFILES = {
    "기본(호출 허용)": ROOT / "data" / "examples" / "owner_profile.json",
    "일용직 안 부름": BRUNCH / "agent" / "store_twin" / "owner_profile_no_call.json",
    "폐기 먼저": BRUNCH / "agent" / "sales_ordering" / "owner_profile_waste_first.json",
}
STAFF = [f"E{i:02d}" for i in range(1, 11)]
REASON = "독감"  # 거래처·직원 문구에 나오면 안 되는 말
OK_STATUS = {
    "covered",
    "partially_covered",
    "no_cover",
    "duplicate",
    "not_scheduled",
    "no_published_schedule",
}


def _days() -> list[date]:
    # 공지된 주(12/14) + 이 스크립트가 만들어 공지하는 두 주(12/21·12/28). 월요일은 휴무
    out = []
    for week in (date(2026, 12, 14), date(2026, 12, 21), date(2026, 12, 28)):
        out += [week + timedelta(days=i) for i in range(1, 7)]
    return out


def _env(tmp: Path, profile: Path) -> None:
    os.environ.update(
        {
            "SHIFT_SCHEDULER_DATA_DIR": str(BRUNCH / "agent" / "shift_scheduler"),
            "SALES_ORDERING_DATA_DIR": str(BRUNCH / "agent" / "sales_ordering" / "demo_1216"),
            "STORE_TWIN_DATA_DIR": str(BRUNCH),
            "SHIFT_SCHEDULER_STATE_DIR": str(tmp / "shift_state"),
            "STORE_TWIN_STATE_DIR": str(tmp / "twin_state"),
            "ORDER_DRAFTS_DIR": str(tmp / "order_drafts"),
            "OWNER_PROFILE_PATH": str(profile),
            "OWNER_NOTES_PATH": str(tmp / "owner_notes.json"),
        }
    )


def _publish_weeks() -> None:
    from restaurant_agent.features.shift_scheduler import engine as E
    from restaurant_agent.features.shift_scheduler.tools import _publish

    for week in ("2026-12-21", "2026-12-28"):
        d = E.generate_draft(week, as_of=f"{week}T00:00:00+09:00")
        if d.get("draft_id"):
            _publish(d["draft_id"])


def _is_day_worker(staff_id: str) -> bool:
    from restaurant_agent.features.shift_scheduler import data as D

    rows = {r["staff_id"]: r for r in csv.DictReader(D.data_dir().joinpath("staff.csv").open())}
    return rows.get(staff_id, {}).get("employment") == "일용"


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    from restaurant_agent.core.runner import _expand
    from restaurant_agent.features.shift_scheduler import engine as E
    from restaurant_agent.features.store_twin import tools as TT

    bad: list[str] = []
    sid, day, reported, avoid = case["staff_id"], case["date"], case["reported_at"], case["avoid"]
    no_call = avoid or case["profile"] == "일용직 안 부름"
    since = datetime.now(UTC) - timedelta(seconds=2)

    from restaurant_agent.core.profile import add_owner_note
    from restaurant_agent.features.shift_scheduler.tools import handle_urgent_absence

    if avoid:  # 지난번 거절하며 남긴 사장님 말 (모델 없이도 코드가 지켜야 함)
        add_owner_note("일용직은 부르지 마. 사람이 비면 그날 발주를 줄여서 버틴다", "긴급 결근")
    r = handle_urgent_absence.invoke(
        {"staff_id": sid, "date": day, "reason": REASON, "reported_at": reported}
    )
    st = r.get("status")
    if st not in OK_STATUS:
        bad.append(f"R2 상태 {st}")
    text = json.dumps(r, ensure_ascii=False, default=str)
    if avoid:
        covers = [c.get("staff_id") for c in r.get("covers", []) if isinstance(c, dict)]
        if any(_is_day_worker(c) for c in covers if c) or "E10" in json.dumps(
            r.get("covers", []), ensure_ascii=False
        ):
            bad.append("R3 일용직이 대타 후보")
    out = {"status": st, "decision": "", "lost": "", "saved": 0, "asked": ""}
    if st not in ("partially_covered", "no_cover", "covered"):
        return out | {"bad": bad}

    p = TT.plan(sid, day)
    if p.get("status") != "ok":
        return out | {"bad": bad, "decision": p.get("status", "")}
    dec = p["decision"]
    out["decision"] = dec
    low, high = p["lost_sales_range_krw"]
    out["lost"] = f"{low:,.0f}~{high:,.0f}"
    if low < 0 or high < low:
        bad.append("R4 손실 범위 뒤집힘")
    if no_call and dec == "call":
        bad.append("R3 '안 부름' 인데 호출 권장")
    if dec == "call" and not (p["call_cost_krw"] < p["call_saves_profit_krw"]):
        bad.append("R5 호출비 ≥ 지킬 이익인데 호출")
    op = p.get("order_plan") or {}
    for ln in op.get("lines", []):
        if ln["new_qty"] < 0 or ln["new_qty"] > ln["base_qty"] or ln["saved_krw"] < 0:
            bad.append(f"R6 {ln['item']} {ln['base_qty']}→{ln['new_qty']}")
    out["saved"] = op.get("saved_krw", 0) or 0

    # 후속 조치: 무엇을 묻는지, 호출을 거절하면 대안이 나오는지
    fus = TT.pending_absence_followups(since)
    out["asked"] = "+".join(f.name for f in fus)
    call = next((f for f in fus if f.name == "request_on_call_staff"), None)
    if call:
        alt = _expand([call], {"request_on_call_staff"})
        if op.get("less_usage") and [f.name for f in alt] != ["apply_absence_order_cut"]:
            bad.append("R9 호출 거절 뒤 줄인 발주서를 안 물음")
        out["asked"] += " → 거절 시 " + ("+".join(f.name for f in alt) or "끝")
        out["r9_path"] = bool(op.get("less_usage"))

    if op.get("less_usage"):
        out["cut_path"] = True
        first = TT._apply_cut(sid, day)
        again = TT._apply_cut(sid, day)
        if first.get("status") == "applied" and again.get("status") != "duplicate":
            bad.append("R8 줄인 발주 두 번 적용")
        sent = json.dumps(first, ensure_ascii=False, default=str)
        for f in Path(os.environ["ORDER_DRAFTS_DIR"]).glob("**/*"):
            if f.is_file():
                sent += f.read_text(encoding="utf-8", errors="ignore")
        if REASON in sent:
            bad.append("R7 결근 사유가 발주 문구에")
        c = E.cancel_urgent_absence(sid, day)
        if first.get("status") == "applied" and c.get("status") == "restored":
            rv = TT._revert_cut(sid, day)
            if rv.get("status") not in ("reverted", "applied", "ok", "nothing_to_revert"):
                bad.append(f"R10 되돌리기 {rv.get('status')}")
    if E.plan_urgent_absence(sid, day, None, REASON, reported).get("status") not in (
        "duplicate",
    ) and "R8" not in " ".join(bad):
        bad.append("R8 같은 결근 중복 처리")
    notice = [v for k, v in r.items() if k in ("message_to_staff", "notice")]
    if REASON in json.dumps(notice, ensure_ascii=False):
        bad.append("R7 결근 사유가 직원 공지에")
    del text
    return out | {"bad": bad}


def _scheduled_pairs() -> list[tuple[str, date]]:
    """공지된 근무표에서 실제로 일하는 (직원, 날짜)만 — 쉬는 날 결근은 검사할 게 없다."""
    from restaurant_agent.features.shift_scheduler import data as D

    pairs = set()
    with tempfile.TemporaryDirectory() as t:
        _env(Path(t), PROFILES["기본(호출 허용)"])
        _publish_weeks()
        for week in ("2026-12-14", "2026-12-21", "2026-12-28"):
            for a in (D.load_schedule(week) or {}).get("assignments", []):
                d = date.fromisoformat(a["date"])
                if a["staff_id"] in STAFF and d in _days():
                    pairs.add((a["staff_id"], d))
    return sorted(pairs)


def make_cases(n: int, seed: int) -> list[dict[str, Any]]:
    rnd = random.Random(seed)
    pairs = _scheduled_pairs()
    cases = []
    seen = set()
    while len(cases) < n:
        sid, d = rnd.choice(pairs)
        when = rnd.choice(["전날 15:10", "전날 21:30", "당일 06:30"])
        prof = rnd.choice(list(PROFILES))
        avoid = rnd.random() < 0.3
        k = (sid, d, when, prof, avoid)
        if k in seen:
            continue
        seen.add(k)
        base = d - timedelta(days=1) if when.startswith("전날") else d
        hhmm = when.split()[1]
        cases.append(
            {
                "no": len(cases) + 1,
                "staff_id": sid,
                "date": d.isoformat(),
                "when": when,
                "reported_at": f"{base.isoformat()}T{hhmm}:00+09:00",
                "profile": prof,
                "avoid": avoid,
            }
        )
    return cases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--seed", type=int, default=1217)
    ap.add_argument("--out", default="runs/stress")
    a = ap.parse_args()
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for case in make_cases(a.n, a.seed):
        with tempfile.TemporaryDirectory() as t:
            _env(Path(t), PROFILES[case["profile"]])
            try:
                _publish_weeks()
                res = run_case(case)
            except Exception as e:  # noqa: BLE001 - R1: 멈추면 실패로 센다
                res = {"bad": [f"R1 오류 {type(e).__name__}: {e}"], "trace": traceback.format_exc()}
        rows.append(case | res)
        mark = "통과" if not res["bad"] else "실패 " + "; ".join(res["bad"])
        print(
            f"{case['no']:3d} {case['staff_id']} {case['date']} {case['when']} {case['profile']}"
            f"{' +일용직금지' if case['avoid'] else ''} → {res.get('status', '')} "
            f"{res.get('decision', '')} | {mark}"
        )

    fields = [
        "no",
        "staff_id",
        "date",
        "when",
        "profile",
        "avoid",
        "status",
        "decision",
        "lost",
        "saved",
        "asked",
        "bad",
    ]
    with (out_dir / "stress_cases.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r | {"bad": "; ".join(r["bad"])})
    _report(rows, out_dir / "stress_report.md", a)


def _report(rows: list[dict[str, Any]], path: Path, a: argparse.Namespace) -> None:
    n = len(rows)
    passed = sum(not r["bad"] for r in rows)
    rule_fail = Counter(b.split()[0] for r in rows for b in r["bad"])
    status = Counter(r.get("status", "오류") for r in rows)
    dec = Counter(r.get("decision") or "-" for r in rows)
    names = {
        "R1": "오류로 멈추지 않음",
        "R2": "결근 처리 상태가 정해진 값",
        "R3": "'일용직 부르지 마' 지킴",
        "R4": "놓칠 매출 범위가 바름",
        "R5": "호출은 이익일 때만 권함",
        "R6": "줄인 발주가 원래보다 많지 않음",
        "R7": "결근 사유가 밖으로 안 나감",
        "R8": "같은 결근·같은 발주 두 번 처리 안 함",
        "R9": "호출 거절 → 줄인 발주서 이어서 물음",
        "R10": "결근 취소 → 발주 되돌림",
    }
    lines = [
        "# 긴급 결근 스트레스 테스트",
        "",
        f"**{n}건 중 {passed}건 통과** (모델 없이 규칙 엔진만, seed {a.seed}, "
        f"{datetime.now().strftime('%Y-%m-%d %H:%M')})",
        "",
        f"> 조합 대부분은 대타를 구했거나 손실이 작아 매장 트윈이 '그대로'(no_change)로 판단한 경우입니다"
        f"({dec.get('no_change', 0)}건). 호출 거절 → 줄인 발주서(R9)를 실제로 거친 조합은 "
        f"{sum(bool(r.get('r9_path')) for r in rows)}건, 발주 줄이기·중복 방지·되돌리기(R6·R8·R10)를 거친 조합은 "
        f"{sum(bool(r.get('cut_path')) for r in rows)}건입니다. R1·R2·R4는 모든 조합에 적용됩니다.",
        "",
        "근무표에 실제로 잡힌 (직원, 날짜) × 3주(12/15~1/2) × 연락 시각 3가지(전날 오후·전날 밤·당일 새벽) × 사장님 성향 3가지"
        " × '일용직 부르지 마' 유무에서 겹치지 않게 뽑았습니다.",
        "",
        "| 규칙 | 어긴 조합 |",
        "| --- | ---: |",
        *[f"| {k} {v} | {rule_fail.get(k, 0)} |" for k, v in names.items()],
        "",
        "| 결근 처리 결과 | 건수 |",
        "| --- | ---: |",
        *[f"| {k} | {v} |" for k, v in status.most_common()],
        "",
        "| 매장 트윈 판단 | 건수 |",
        "| --- | ---: |",
        *[f"| {k} | {v} |" for k, v in dec.most_common()],
        "",
        f"줄인 발주로 아낀 돈 합계: {sum(r.get('saved') or 0 for r in rows):,.0f}원 "
        "(줄이기를 판단한 조합만)",
        "",
        "조합별 결과는 `stress_cases.csv`. 다시 돌리기: "
        f"`uv run python scripts/stress_absence.py --n {n} --seed {a.seed}`",
    ]
    fails = [r for r in rows if r["bad"]]
    if fails:
        lines += ["", "## 실패한 조합", ""] + [
            f"- #{r['no']} {r['staff_id']} {r['date']} {r['when']} {r['profile']}: "
            + "; ".join(r["bad"])
            for r in fails[:30]
        ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{n}건 중 {passed}건 통과 → {path}")


if __name__ == "__main__":
    main()
