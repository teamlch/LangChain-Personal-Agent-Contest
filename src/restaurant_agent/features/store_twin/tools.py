"""매장 트윈 도구: 긴급 휴무(기능 3) → 놓칠 매출 → 호출 vs 발주 줄이기(기능 1).

계산은 twin.py 가 결정적으로 하고, 모델은 결과를 사장님께 설명한다.
기능 1·3 코드는 고치지 않고 공개 함수·도구만 부른다 (발주 계산은 기능 1 plan_usage_change, 발주서는 submit_order_draft·request_order_correction).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from restaurant_agent.core.calendar import now_kst
from restaurant_agent.core.config import Settings
from restaurant_agent.core.wording import amount as _amount
from restaurant_agent.features.shift_scheduler import data as SD
from restaurant_agent.features.store_twin import twin as T


def _error(tool_name: str, exc: Exception) -> dict[str, Any]:
    return {"status": "error", "tool": tool_name, "message": str(exc)}


def _profile_policy() -> dict[str, Any]:
    """현재 사장님 프로필 → 발주 기준(기능 1과 같은 규칙) + 품절 회피 여부 + 일용직 호출 방침."""
    from restaurant_agent.core.config import Settings
    from restaurant_agent.core.profile import OwnerProfile
    from restaurant_agent.features.sales_ordering.prompts import ordering_policy

    try:
        profile = OwnerProfile.load(Settings.load().profile_path)
    except Exception:  # noqa: BLE001 - 프로필이 없으면 기본값
        return {
            "safety_stock_pct": 10.0,
            "max_waste_pct": None,
            "stockout_first": False,
            "allow_calls": True,
        }
    from restaurant_agent.core.profile import owner_forbids_day_workers

    policy = ordering_policy(profile)
    return {
        **policy,
        "stockout_first": T.stockout_averse(profile.preferences, profile.goal),
        # 프로필 설정 또는 사장님이 거절하며 남긴 말('일용직은 부르지 마') 둘 다 따른다
        "allow_calls": T.calls_allowed(profile.preferences) and not owner_forbids_day_workers(),
    }


def plan(staff_id: str, date: str, reported_at: str | None = None) -> dict[str, Any]:
    p = _profile_policy()
    return T.plan_absence_orders(
        staff_id,
        date,
        reported_at,
        p["safety_stock_pct"],
        p["max_waste_pct"],
        stockout_first=p["stockout_first"],
        allow_calls=p["allow_calls"],
    )


# ---- 읽기·계산 도구 -------------------------------------------------------------------------


@tool
def assess_absence_impact(
    staff_id: str, date: str, reported_at: str | None = None
) -> dict[str, Any]:
    """긴급 휴무로 빈 칸이 생긴 날의 매출·발주 영향을 매장 트윈으로 계산한다.

    먼저 기능 3(shift_scheduler)이 handle_urgent_absence 로 대타를 찾은 뒤에 부른다 (그 결과를 읽는다).
    30분 칸마다 예상 손님(최근 4주 같은 요일)과 일할 사람(주방·홀)을 비교해 놓칠 주문을 계산하고,
    놓칠 메뉴 → 덜 쓰는 재료 → 아직 주문할 수 있는 다음 납품분 발주를 얼마나 줄일지 낸다.

    decision:
    - no_change: 대타로 인원이 그대로이거나 영향이 작다 → 발주 그대로라고 한 줄 보고
    - call: 일용직 호출 비용 < 호출로 지킬 이익 → request_on_call_staff 로 호출 승인을 요청.
      발주는 그대로. order_plan 은 호출이 안 될 때 쓰는 대안으로만 보고
    - cut_order: 호출이 어렵거나 손해 → apply_absence_order_cut 으로 줄인 발주서 승인을 요청
    slots: 칸별 손님·인원 변화·놓칠 비율 표. lost_sales_range_krw: [작은 쪽, 큰 쪽] 손실 범위 (보통·잘 버팀 중).
    order_plan.by_supplier: 거래처·납품일별 줄일 품목(base_qty → new_qty), 주문 마감(order_by), 절약액.
    """
    try:
        return plan(staff_id, date, reported_at)
    except Exception as exc:  # noqa: BLE001
        return _error("assess_absence_impact", exc)


# ---- 외부 영향 도구 (승인 필요) ----------------------------------------------------------------


def _alerts_path() -> Path:
    return Settings.load().runs_dir / "alerts.jsonl"


def _owner_alert(title: str, body: str) -> dict[str, Any]:
    """사장님 알림 화면(runs/alerts.jsonl)에 남긴다. 형식은 기능 2 send_owner_alert 와 같다."""
    path = _alerts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"sent_at": now_kst().isoformat(), "title": title, "body": body, "event_ids": []}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def _cannot_cut_alert(p: dict[str, Any]) -> dict[str, Any] | None:
    """발주로 못 줄여 남을 재료를 사장님께 알린다. 없으면 None."""
    left = p["order_plan"].get("cannot_cut") or []
    if not left:
        return None
    lines = [
        f"- {x['item']} ({x['supplier']}): 약 {_amount(x['less_usage'], x['unit'])} — {x['reason']}"
        for x in left
    ]
    total = round(sum(x["value_krw"] for x in left), -2)
    body = "\n".join(
        [
            f"{p['date_text']} 직원 결근으로 덜 쓰게 될 재료 중 발주로 줄이지 못한 것입니다 "
            f"(약 {total:,}원어치).",
            *lines,
            "다음 매출 마감 추천에는 덜 쓴 양을 반영했습니다. 남는 재료는 유통기한 안에 쓸 메뉴를 검토해 주세요.",
        ]
    )
    return _owner_alert(
        f"[발주 조정 못 함] {p['date_text']} 결근 — 남을 재료 {len(left)}가지", body
    )


def _order_change_text(op: dict[str, Any]) -> str:
    """승인 문구: 이미 넣은 발주를 고치는 것과 새 발주서, 못 줄이는 재료를 나눠 보여 준다."""

    def group(s: dict[str, Any]) -> str:
        day = T._md(datetime.fromisoformat(s["delivery_date"]).date())
        cuts = ", ".join(f"{c['item']} {c['base_qty']:g}→{c['new_qty']:g}" for c in s["cuts"])
        return f"{day} {s['supplier']} {cuts}"

    fix = [group(s) for s in op.get("by_supplier", []) if s.get("correction_of")]
    new = [group(s) for s in op.get("by_supplier", []) if not s.get("correction_of")]
    left = op.get("cannot_cut") or []
    parts = []
    if fix:
        parts.append("이미 넣은 발주 수정: " + "; ".join(fix) + ".")
    if new:
        parts.append("새 발주서: " + "; ".join(new) + ".")
    if not fix and not new:
        parts.append("발주로 줄일 수 있는 건 없습니다.")
    if left:
        names = ", ".join(x["item"] for x in left[:3]) + (
            f" 등 {len(left)}가지" if len(left) > 3 else ""
        )
        parts.append(f"발주로 못 줄이는 재료({names})는 알림으로 남깁니다.")
    parts.append("다음 매출 마감 추천에 덜 쓸 양을 반영합니다.")
    return " ".join(parts)


def _apply_cut(staff_id: str, date: str) -> dict[str, Any]:
    from restaurant_agent.features.sales_ordering.tools import (
        record_usage_adjustment,
        request_order_correction,
        submit_order_draft,
    )

    key = f"{staff_id}|{SD.parse_date(date).isoformat()}"
    done = T.load_applied().get(key)
    if done:
        return {"status": "duplicate", "key": key, "first": done}
    p = plan(staff_id, date)
    if p.get("status") != "ok":
        return p
    op = p.get("order_plan")
    if not op or not op.get("less_usage"):
        return {"status": "nothing_to_cut", "key": key, "why": p.get("why")}
    # 줄일 발주가 없어도(못 줄이는 재료만 있어도) 알림과 소진 보정은 남긴다: 다음 발주가 결근을 알게
    files = []
    for s in op["by_supplier"]:
        cuts = ", ".join(f"{c['item']} {c['base_qty']:g}→{c['new_qty']:g}" for c in s["cuts"])
        if s.get("correction_of"):
            # 이미 넣은 발주(승인한 발주서·실제 발주)가 있고 주문 마감 전 → 그 발주를 고친다
            r = request_order_correction.invoke(
                {
                    "order_id": s["correction_of"],
                    "supplier": s["supplier"],
                    "original_items": s["original_items"],
                    "proposed_items": s["order_items"],
                    "reasons": [
                        f"{p['date_text']} 직원 긴급 결근으로 놓칠 매출만큼 줄임: {cuts} "
                        f"(약 {s['saved_krw']:,}원 절약)"
                    ],
                    "delivery_date": s["delivery_date"],
                }
            )
        else:
            memo = (
                # 거래처로 가는 문서라 직원 이름·결근 사유는 쓰지 않는다
                f"{p['date_text']} 직원 긴급 결근으로 일손 부족 → 놓칠 매출만큼 줄인 발주서 "
                f"(기능 1 추천 대비: {cuts}, 약 {s['saved_krw']:,}원 절약)"
            )
            r = submit_order_draft.invoke(
                {
                    "supplier": s["supplier"],
                    "items": s["order_items"],
                    "delivery_date": s["delivery_date"],
                    "memo": memo,
                }
            )
        files.append(
            {
                "supplier": s["supplier"],
                "delivery_date": s["delivery_date"],
                "correction_of": s.get("correction_of"),
                "items": s["order_items"],  # 결과물 카드(거래처 문자)용
                **r,
            }
        )
    # 기능 1 에 그날 덜 쓸 양을 알린다: 이게 없으면 매출 마감 추천이 줄인 수량을 평소대로 다시 채운다.
    # key 가 같으면 덮어써서 두 번 빼지 않는다. 결근이 취소되면 같은 key 에 빈 값을 기록해 지운다.
    # 사유는 사장님 보고에 그대로 나오므로 직원 이름 없이 상황만.
    # plan 미리보기와 같은 key·사유로 기록한다 (기능 1 plan_usage_change 가 이 key 를 바꿔 쳐서 계산했다)
    record_usage_adjustment(
        T.adjustment_key(staff_id, SD.parse_date(date)),
        p["date"],
        op["less_usage"],
        T.ABSENCE_REASON,
    )
    alert = _cannot_cut_alert(p)
    entry = {
        "status": "applied",
        "date": p["date"],
        # 결근이 취소되면 되돌릴 양 (revert_absence_order_cut)
        "cuts": [
            {
                "supplier": s["supplier"],
                "delivery_date": s["delivery_date"],
                "item": c["item"],
                "unit": c["unit"],
                "qty": c["base_qty"] - c["new_qty"],
            }
            for s in op["by_supplier"]
            for c in s["cuts"]
        ],
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "saved_krw": op["saved_krw"],
        "files": [f.get("file") for f in files],
        "alert": alert["title"] if alert else None,
    }
    T.record_applied(key, entry)
    return {
        "status": "applied",
        "key": key,
        "saved_krw": entry["saved_krw"],
        "drafts": [f for f in files if not f.get("correction_of")],
        "corrections": [f for f in files if f.get("correction_of")],
        "owner_alert": alert,
    }


@tool
def apply_absence_order_cut(staff_id: str, date: str) -> dict[str, Any]:
    """긴급 휴무로 놓칠 매출만큼 줄인 발주서를 거래처별로 만든다. 실행 전 사장님 승인이 필요하다.

    assess_absence_impact 의 order_plan 그대로 (기능 1 추천에서 줄일 품목만 바꾼 완성 발주서).
    그 거래처·납품일에 이미 넣은 발주가 있으면(correction_of) 새 발주서 대신 그 발주를 고친 수정 발주서를 만든다.
    마감이 지나 못 줄이는 재료(cannot_cut)는 사장님 알림으로 따로 남긴다 (결과의 owner_alert).
    같은 직원·같은 날짜는 한 번만 적용한다 (다시 부르면 duplicate).
    """
    try:
        return _apply_cut(staff_id, date)
    except Exception as exc:  # noqa: BLE001
        return _error("apply_absence_order_cut", exc)


def _request_call(staff_id: str, date: str) -> dict[str, Any]:
    p = plan(staff_id, date)
    if p.get("status") != "ok":
        return p
    calls = [g for g in p["gaps"] if g.get("callable")]
    if not calls:
        return {"status": "nothing_to_call", "why": p.get("why")}
    lines = [f"[대타 요청] {g['cell']} — {g['call']}" for g in calls]
    outbox = SD.state_dir() / "outbox" / f"call-{staff_id}-{p['date']}.txt"
    outbox.parent.mkdir(parents=True, exist_ok=True)
    outbox.write_text("\n".join(lines), encoding="utf-8")
    T.record_applied(
        f"{p['key']}|call",
        {
            "status": "call_requested",
            "at": datetime.now().isoformat(timespec="seconds"),
            "cost_krw": p["call_cost_krw"],
        },
    )
    return {
        "status": "sent",
        "sent": False,
        "file": str(outbox),
        "requests": lines,
        "cost_krw": p["call_cost_krw"],
    }


@tool
def request_on_call_staff(staff_id: str, date: str) -> dict[str, Any]:
    """긴급 휴무로 빈 칸에 일용직(단기 인력) 호출 요청을 보낸다. 실행 전 사장님 승인이 필요하다.

    호출할 수 있는 칸(시작까지 2시간 이상)만 보낸다. 지금은 실제 전송 대신 outbox 파일을 만든다.
    """
    try:
        return _request_call(staff_id, date)
    except Exception as exc:  # noqa: BLE001
        return _error("request_on_call_staff", exc)


# ---- 기능 3 이 결과에 붙이는 요약 ------------------------------------------------------------


def impact_summary(
    staff_id: str, date: str, reported_at: str | None = None
) -> dict[str, Any] | None:
    """기능 3 handle_urgent_absence 결과에 바로 붙일 짧은 요약 (모델이 트윈을 안 불러도 보고에 들어가게)."""
    p = plan(staff_id, date, reported_at)
    if p.get("status") != "ok":
        return None
    low, high = p["lost_sales_range_krw"]
    next_step = {
        "no_change": "발주 그대로, 추가 승인 없음",
        "call": f"실행이 끝나면 일용직 호출 요청(약 {_won(p['call_cost_krw'])}) 승인을 묻습니다. 발주는 그대로",
        "cut_order": "실행이 끝나면 놓칠 매출만큼 줄인 발주서 승인을 묻습니다",
    }[p["decision"]]
    plan_b = p.get("order_plan") or {}
    return {
        "headline": f"예상 매출 손실 {_won(low)}~{_won(high)} → {p['why']}",
        "decision": p["decision"],
        "lost_slots": [
            {
                "slot": s["slot"],
                "kitchen": s["kitchen"],
                "hall": s["hall"],
                "lost_pct": s["lost_pct"],
            }
            for s in p["slots"]
            if s["lost_pct"] > 0
        ],
        "call_cost_krw": p["call_cost_krw"],
        "call_saves_profit_krw": p["call_saves_profit_krw"],
        "order_cut_saved_krw": plan_b.get("saved_krw", 0),
        "next_step": next_step,
        "basis": p["demand_basis"] + " · 처리량은 과거 기록 기준 추정, 숙련도 구분 없음",
    }


# ---- 결근 취소 → 되돌리기 ------------------------------------------------------------------


def cancellation_effects(staff_id: str, date: str) -> dict[str, Any]:
    """취소된 결근 때문에 이미 했던 일과 되돌릴 일."""
    key = f"{staff_id}|{SD.parse_date(date).isoformat()}"
    applied = T.load_applied()
    todo = []
    call = applied.get(f"{key}|call")
    if call and call.get("status") == "call_requested":
        todo.append("일용직(단기 인력)에게 호출 취소 연락 (자동 전송 안 함)")
    cut = applied.get(key)
    if cut and cut.get("status") == "applied":
        todo.append(
            f"결근 때문에 줄인 발주(약 {_won(cut.get('saved_krw', 0))})를 되돌릴지 실행 끝에 승인을 묻습니다"
        )
    return {
        "call_requested": bool(call),
        "order_cut_applied": bool(cut and cut.get("status") == "applied"),
        "todo": todo or ["되돌릴 일 없음"],
    }


def _revert_cut(staff_id: str, date: str) -> dict[str, Any]:
    from restaurant_agent.features.sales_ordering.tools import drafts_dir, record_usage_adjustment

    day = SD.parse_date(date).isoformat()
    key = f"{staff_id}|{day}"
    entry = T.load_applied().get(key)
    if not entry or entry.get("status") != "applied":
        return {"status": "nothing_to_revert", "key": key}
    # 기능 1 소진 보정 취소 (같은 key 에 빈 값)
    record_usage_adjustment(f"store_twin|{key}", day, {}, "")
    cuts = entry.get("cuts", [])
    lines = [
        f"| {c['supplier']} | {c['delivery_date']} | {c['item']} | +{c['qty']:g} | {c['unit']} |"
        for c in cuts
        if c["qty"]
    ]
    path = drafts_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-결근취소_추가발주.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# 결근 취소 → 줄였던 발주 되돌리기\n\n"
        f"{day} 직원 결근이 취소되어, 그때 줄였던 수량만큼 다시 주문이 필요합니다 (거래처 마감 확인).\n\n"
        "| 거래처 | 납품일 | 품목 | 추가 | 단위 |\n|---|---|---|---:|---|\n"
        + "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )
    T.record_applied(
        key,
        {
            **entry,
            "status": "reverted",
            "reverted_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    return {"status": "reverted", "key": key, "file": str(path), "add_back": cuts}


@tool
def revert_absence_order_cut(staff_id: str, date: str) -> dict[str, Any]:
    """결근이 취소됐을 때, 그 결근 때문에 줄였던 발주를 되돌린다. 실행 전 사장님 승인이 필요하다.

    기능 1 소진 보정을 지우고(마감 추천이 다시 평소대로), 줄였던 수량만큼 추가 발주 메모를 만든다.
    """
    try:
        return _revert_cut(staff_id, date)
    except Exception as exc:  # noqa: BLE001
        return _error("revert_absence_order_cut", exc)


# ---- 꼭 해야 할 후속 조치 (core Feature.followups) -----------------------------------------------


def _since(rec_time: str | None, since: datetime) -> bool:
    if not rec_time:
        return False
    at = datetime.fromisoformat(rec_time)
    at = at.astimezone() if at.tzinfo is None else at
    # 기록은 초 단위로 저장되므로 실행 시작 시각도 초 단위로 맞춰 비교한다
    return at >= since.replace(microsecond=0)


def _pending_reverts(since: datetime) -> list:
    """이번 실행에서 취소된 결근 중 발주를 줄였던 것 → 되돌릴지 승인을 묻는다."""
    from restaurant_agent.core.feature import Followup

    applied = T.load_applied()
    out = []
    for key, rec in SD.load_urgent_log().items():
        if rec.get("status") != "cancelled" or not _since(rec.get("cancelled_at"), since):
            continue
        entry = applied.get(key)
        if not entry or entry.get("status") != "applied":
            continue
        staff_id, day = key.split("|")
        items = ", ".join(f"{c['item']} +{c['qty']:g}" for c in entry.get("cuts", []) if c["qty"])
        out.append(
            Followup(
                name="revert_absence_order_cut",
                args={"staff_id": staff_id, "date": day},
                description=f"{day} 결근이 취소됐습니다. 그때 줄였던 발주를 되돌릴까요? "
                f"({items or '품목 없음'}, 마감 추천도 평소대로)",
                execute=lambda s=staff_id, d=day: _revert_cut(s, d),
            )
        )
    return out


def _handled_since(since: datetime) -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for key, rec in SD.load_urgent_log().items():
        handled = rec.get("handled_at")
        if not handled:
            continue
        at = datetime.fromisoformat(handled)
        at = at.astimezone() if at.tzinfo is None else at
        # handled_at 은 초 단위로 저장되므로 실행 시작 시각도 초 단위로 맞춰 비교한다
        if at >= since.replace(microsecond=0) and rec.get("status") in (
            "partially_covered",
            "no_cover",
        ):
            staff_id, day = key.split("|")
            out.append((staff_id, day, rec))
    return out


def _won(x: float) -> str:
    return f"{x:,.0f}원"


def pending_absence_followups(since: datetime) -> list:
    """이번 실행에서 대타를 다 못 구한 긴급 휴무가 있으면, 모델이 깜빡해도 다음 단계 승인을 꼭 묻는다.

    - call: 일용직 호출 요청 승인 (발주는 그대로)
    - cut_order: 놓칠 매출만큼 줄인 발주서 승인
    - no_change: 묻지 않음 (영향 작음)
    이미 적용했거나, 같은 실행에서 사장님이 같은 도구를 거절했으면 다시 묻지 않는다(core).
    """
    from restaurant_agent.core.feature import Followup

    out = _pending_reverts(since)
    if not T.has_data():
        return out
    for staff_id, day, _rec in _handled_since(since):
        try:
            p = plan(staff_id, day)
        except Exception:  # noqa: BLE001 - 후속 조치 계산 실패가 실행 전체를 막지 않게
            continue
        if p.get("status") != "ok" or p.get("already_applied"):
            continue
        low, high = p["lost_sales_range_krw"]
        head = (
            f"{p['date_text']} {p['staff_name']} 빈 칸: 예상 매출 손실 {_won(low)}~{_won(high)} "
            f"(하루 예상 {_won(p['expected_day_sales_krw'])}). "
        )
        plan_b = p.get("order_plan") or {}
        cut_text = _order_change_text(plan_b)
        if p["decision"] == "call" and f"{p['key']}|call" not in T.load_applied():
            out.append(
                Followup(
                    name="request_on_call_staff",
                    args={"staff_id": staff_id, "date": day},
                    description=head
                    + f"{p['why']}. 일용직 호출 요청을 보낼까요? (약 {_won(p['call_cost_krw'])})"
                    + (f" 호출이 안 되면 발주 줄이기안: {cut_text}" if cut_text else ""),
                    execute=lambda s=staff_id, d=day: _request_call(s, d),
                    # 호출을 거절하면 놓칠 매출은 그대로 → 줄인 발주서를 이어서 묻는다
                    fallback=lambda s=staff_id, d=day: _cut_after_call_rejected(s, d),
                )
            )
        elif p["decision"] == "cut_order" and plan_b.get("less_usage"):
            saved = f" (약 {_won(plan_b['saved_krw'])} 절약)" if plan_b.get("saved_krw") else ""
            out.append(
                Followup(
                    name="apply_absence_order_cut",
                    args={"staff_id": staff_id, "date": day},
                    description=head + f"{p['why']}. {cut_text} 진행할까요?{saved}",
                    execute=lambda s=staff_id, d=day: _apply_cut(s, d),
                )
            )
    return out


def _cut_after_call_rejected(staff_id: str, day: str) -> list:
    """일용직 호출을 거절했을 때 대신 물을 '줄인 발주서' 후속 조치 (줄일 게 없거나 이미 했으면 빈 목록)."""
    from restaurant_agent.core.feature import Followup

    try:
        p = plan(staff_id, day)
    except Exception:  # noqa: BLE001 - 대안 계산 실패가 실행 전체를 막지 않게
        return []
    plan_b = p.get("order_plan") or {}
    if p.get("status") != "ok" or p.get("already_applied") or not plan_b.get("less_usage"):
        return []
    saved = f" (약 {_won(plan_b['saved_krw'])} 절약)" if plan_b.get("saved_krw") else ""
    return [
        Followup(
            name="apply_absence_order_cut",
            args={"staff_id": staff_id, "date": day},
            description=f"일용직을 부르지 않으면 {p['date_text']}에 놓칠 매출만큼 재료가 남습니다. "
            f"{_order_change_text(plan_b)} 진행할까요?{saved}",
            execute=lambda s=staff_id, d=day: _apply_cut(s, d),
        )
    ]


TOOLS = [
    assess_absence_impact,
    apply_absence_order_cut,
    request_on_call_staff,
    revert_absence_order_cut,
]

APPROVAL_REQUIRED = ("apply_absence_order_cut", "request_on_call_staff", "revert_absence_order_cut")
