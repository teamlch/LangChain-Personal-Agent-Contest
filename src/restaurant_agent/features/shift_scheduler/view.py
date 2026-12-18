"""사장님 화면의 '근무표' 메뉴가 읽는 형태 (읽기 전용).

공지된 근무표(없으면 데이터 폴더의 기존 근무표)나 아직 공지 전인 초안을
직원 × 요일 표, 근무조별 인원 부족, 긴급 결근, 대기 중인 직원 요청으로 정리한다.
아무것도 쓰지 않으므로 화면에서 여러 번 불러도 상태가 바뀌지 않는다.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

from restaurant_agent.core.calendar import now_kst
from restaurant_agent.features.shift_scheduler import data as D
from restaurant_agent.features.shift_scheduler import engine as E

REQUEST_LABEL = {
    "day_off": "휴무",
    "swap": "근무 교환",
    "availability_change": "가능 시간 변경",
}


def _today() -> date:
    """'오늘' (AGENT_TODAY 로 고정 가능, 기본은 한국 시간)."""
    fixed = os.getenv("AGENT_TODAY", "").strip()
    return date.fromisoformat(fixed) if fixed else now_kst().date()


def _week_start(d: date) -> str:
    return (d - timedelta(days=d.weekday())).isoformat()


def list_weeks() -> list[dict[str, Any]]:
    """근무표나 초안이 있는 주 (최근 주가 먼저)."""
    published = {p.stem for p in (D.state_dir() / "published").glob("*.json")}
    original = {p.stem for p in (D.data_dir() / "schedules").glob("*.json")}
    drafts: dict[str, int] = {}
    for d in D.list_drafts():
        drafts[d["week_start"]] = drafts.get(d["week_start"], 0) + 1
    weeks = sorted(published | original | set(drafts), reverse=True)
    return [
        {
            "week_start": w,
            "published": w in published or w in original,
            "drafts": drafts.get(w, 0),
        }
        for w in weeks
    ]


def default_week(today: date | None = None) -> str | None:
    """이번 주 근무표가 있으면 이번 주, 없으면 근무표가 있는 가장 가까운 주."""
    weeks = [w["week_start"] for w in list_weeks()]
    if not weeks:
        return None
    this_week = _week_start(today or _today())
    if this_week in weeks:
        return this_week
    return min(
        weeks, key=lambda w: abs((date.fromisoformat(w) - date.fromisoformat(this_week)).days)
    )


def _drafts_for(week_start: str, published: dict[str, Any] | None) -> list[dict[str, Any]]:
    used = (published or {}).get("source_draft_id")
    out = []
    for d in D.list_drafts():
        if d["week_start"] != week_start:
            continue
        out.append(
            {
                "draft_id": d["draft_id"],
                "kind": "긴급 결근" if d.get("kind") == "urgent_absence" else "주간 초안",
                "created_at": d.get("created_at"),
                "published": d["draft_id"] == used,
                # 번호는 주마다 차례로 붙는다. 공지된 초안보다 앞 번호면 이미 대체된 지난 초안
                "superseded": bool(used) and d["draft_id"] < used,
                "reflected_requests": len(d.get("reflected_requests", [])),
                "unmet_requests": len(d.get("unmet_requests", [])),
                "call_suggestions": len(d.get("call_suggestions", [])),
            }
        )
    return sorted(out, key=lambda x: x["draft_id"], reverse=True)


def week_view(week_start: str, draft_id: str | None = None) -> dict[str, Any]:
    """week_start 주 근무표를 화면용으로. draft_id 를 주면 그 초안을 보여 준다.

    공지된 근무표가 없고 초안만 있는 주는 가장 최근 초안을 보여 준다 (승인 전에 봐야 하므로).
    """
    ctx = E.Context(week_start)
    published = D.load_schedule(week_start)
    drafts = _drafts_for(week_start, published)
    if not draft_id and not published and drafts:
        draft_id = drafts[0]["draft_id"]
    schedule: dict[str, Any] | None
    if draft_id:
        schedule = D.load_draft(draft_id)
        if not schedule or schedule.get("week_start") != week_start:
            raise KeyError(draft_id)
        source = "draft"
    else:
        schedule = published
        source = "published" if published else "none"
    assignments = [a for a in (schedule or {}).get("assignments", []) if a["staff_id"] in ctx.staff]

    days = [
        {"date": d.isoformat(), "weekday": D.weekday_name(d), "open": ctx.is_open(d)}
        for d in ctx.days
    ]
    blocks = E.staff_days(ctx, assignments)
    hours = E.weekly_hours(ctx, assignments)
    role_order = {"주방": 0, "홀": 1}
    staff_rows = []
    for sid, st in sorted(ctx.staff.items(), key=lambda kv: (role_order.get(kv[1].role, 9), kv[0])):
        cells: dict[str, list[str]] = {}
        for d in days:
            pieces = blocks.get((sid, d["date"]), [])
            if pieces:
                cells[d["date"]] = [
                    f"{D.to_hhmm(p['start'])}-{D.to_hhmm(p['end'])}" for p in pieces
                ]
        cross = sorted(
            {a["date"] for a in assignments if a["staff_id"] == sid and a.get("cross_role")}
        )
        staff_rows.append(
            {
                "staff_id": sid,
                "name": st.name,
                "role": st.role,
                "senior": st.is_senior,
                "day_worker": E._is_day_worker(st),
                "hours": round(hours.get(sid, 0.0), 1),
                "max_hours": ctx.caps.get(sid),
                "cells": cells,
                "cross_role_dates": cross,
            }
        )

    shortages = []
    if schedule:
        for n in E.estimate_needs(ctx):
            have = sum(
                1
                for a in assignments
                if a["date"] == n["date"]
                and a["shift_id"] == n["shift_id"]
                and a["role"] == n["role"]
            )
            if have < n["need"]:
                shortages.append(
                    {
                        "date": n["date"],
                        "weekday": n["weekday"],
                        "shift": n["shift"],
                        "role": n["role"],
                        "need": n["need"],
                        "have": have,
                    }
                )

    week_dates = {d["date"] for d in days}
    urgent = []
    for key, rec in D.load_urgent_log().items():
        sid, _, ds = key.partition("|")
        if ds not in week_dates:
            continue
        urgent.append(
            {
                "date": ds,
                "staff_id": sid,
                "name": rec.get("name") or getattr(ctx.staff.get(sid), "name", sid),
                "status": rec.get("status"),
                "gaps": len(rec.get("gaps") or []),
            }
        )

    pending = []
    for r in D.load_requests():
        if r.get("status", "pending") != "pending" or not D.request_in_week(r, week_start):
            continue
        st = ctx.staff.get(r["staff_id"])
        pending.append(
            {
                "request_id": r["request_id"],
                "name": st.name if st else r["staff_id"],
                "type": REQUEST_LABEL.get(r["type"], r["type"]),
                "date": r.get("date") or r.get("effective_from"),
                "reason": r.get("reason", ""),
            }
        )

    return {
        "week_start": week_start,
        "source": source,
        "draft_id": draft_id,
        "published_at": (published or {}).get("published_at"),
        "days": days,
        "shifts": [
            {"id": k, "label": ctx.shift_label(k)}
            for k in sorted(ctx.shifts, key=lambda k: ctx.shifts[k]["start_min"])
        ],
        "staff": staff_rows,
        "shortages": shortages,
        "urgent_absences": sorted(urgent, key=lambda u: u["date"]),
        "pending_requests": pending,
        "has_published": published is not None,
        "drafts": drafts,
        "weeks": list_weeks(),
    }
