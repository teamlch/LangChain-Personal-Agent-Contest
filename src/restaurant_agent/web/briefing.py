"""사장님 아침 브리핑: 흩어진 승인 대기·보낼 문자·다가오는 일정을 '오늘 할 일' 한 장으로 줄인다.

사장님은 화면 여러 개를 돌아다니지 않는다. 카톡 한 통처럼 읽히게
  1) 한 줄 인사 + 오늘 할 일 개수
  2) 결정할 일: 무엇을 하는지 한 문장 + 돈(쓰는 돈/지키는 돈)이 있으면 같이 + "승인할까요?"
  3) 보낼 문자: 승인해서 만들어진 거래처·직원용 문장 (복사해서 바로 보냄)
  4) 미리 알아 둘 일: 3일 안에 손님 수를 크게 바꾸는 일정
을 만들고, 전체를 카톡에 그대로 붙일 수 있는 본문(text)도 같이 돌려준다.

모델을 부르지 않는 순수 함수라 화면이 몇 초마다 불러도 된다. 기능 코드는 고치지 않고,
승인 요청(args)과 근무표 초안 파일(읽기만)에서 문장을 만든다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from restaurant_agent.core.wording import with_unit

WEEKDAYS = "월화수목금토일"
FEATURE_OF_TOOL = {
    "send_owner_alert": "event_scout",
    "submit_order_draft": "sales_ordering",
    "request_order_correction": "sales_ordering",
    "publish_schedule": "shift_scheduler",
    "request_on_call_staff": "store_twin",
    "apply_absence_order_cut": "store_twin",
}
IMPACT_NOTICE_PCT = 10  # 이 이상 손님 수가 바뀌는 일정만 '미리 알아 둘 일'로
HEADS_UP_DAYS = 3
READY_HOURS = 24

DraftLookup = Callable[[str], dict[str, Any] | None]


def _md(text: Any) -> str:
    try:
        d = date.fromisoformat(str(text)[:10])
    except ValueError:
        return str(text)
    return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"


def _won(value: Any) -> str:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return ""
    if n >= 10000:
        man = n / 10000
        return f"{man:.1f}".rstrip("0").rstrip(".") + "만원"
    return f"{n:,}원"


def _first_line(text: Any, limit: int = 60) -> str:
    line = next((s.strip() for s in str(text or "").splitlines() if s.strip()), "")
    line = line.lstrip("#-• ").strip()
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _qty(it: dict[str, Any]) -> str:
    q = it.get("qty")
    if isinstance(q, float) and q.is_integer():
        q = int(q)
    return with_unit(str(q), str(it.get("unit") or ""))


def _items_phrase(items: Any, show: int = 2) -> str:
    items = [i for i in (items or []) if isinstance(i, dict)]
    if not items:
        return ""
    head = ", ".join(f"{i.get('item')} {_qty(i)}" for i in items[:show])
    rest = len(items) - show
    return f"{head} 외 {rest}개" if rest > 0 else head


def _greeting(owner: str, now: datetime) -> str:
    name = f"{owner} 사장님" if owner else "사장님"
    h = now.hour
    if h < 11:
        return f"{name}, 좋은 아침이에요."
    if h < 15:
        return f"{name}, 점심 장사 고생 많으세요."
    if h < 19:
        return f"{name}, 오늘도 수고 많으셨어요."
    return f"{name}, 오늘 하루 고생하셨어요."


# ---- 결정할 일 (승인 요청 1건 → 한 문장) ---------------------------------------------------


def describe_request(
    req: dict[str, Any], draft_lookup: DraftLookup | None = None
) -> dict[str, Any]:
    """승인 요청 1건 → {tool, feature, sentence, detail, cost, protect}. 모르는 도구도 문장은 만든다."""
    name = str(req.get("name", ""))
    args = req.get("args") or {}
    out: dict[str, Any] = {
        "tool": name,
        "feature": FEATURE_OF_TOOL.get(name, ""),
        "sentence": "",
        "detail": "",
        "cost": "",
        "protect": "",
    }
    if name == "send_owner_alert":
        out["sentence"] = f"알림 받기: {_first_line(args.get('title')) or '새 일정'}"
        out["detail"] = _first_line(args.get("body"), 90)
    elif name == "submit_order_draft":
        supplier = args.get("supplier") or "거래처"
        when = f" ({_md(args['delivery_date'])} 납품)" if args.get("delivery_date") else ""
        out["sentence"] = f"{supplier}에 발주 넣기{when}: {_items_phrase(args.get('items'))}"
        out["detail"] = _first_line(args.get("note_to_owner"), 90)
    elif name == "request_order_correction":
        supplier = args.get("supplier") or "거래처"
        reasons = [str(r) for r in (args.get("reasons") or []) if str(r).strip()]
        out["sentence"] = f"{supplier} 발주 고치기: {_items_phrase(args.get('proposed_items'))}"
        if reasons:
            more = f" (외 {len(reasons) - 1}건)" if len(reasons) > 1 else ""
            out["detail"] = f"이유: {_first_line(reasons[0], 80)}{more}"
    elif name == "publish_schedule":
        out.update(_describe_schedule(args, draft_lookup))
    elif name in ("request_on_call_staff", "apply_absence_order_cut"):
        out.update(_describe_absence(name, args, str(req.get("description") or "")))
    else:
        out["sentence"] = _first_line(req.get("description")) or name
    return out


_WON = re.compile(r"약 ([\d,]+)원")


def _describe_absence(name: str, args: dict[str, Any], desc: str) -> dict[str, str]:
    """매장 트윈(긴급 결근) 승인: 설명 첫 문장(누가·언제·손실 범위)을 한 문장으로, 돈은 따로."""
    call = name == "request_on_call_staff"
    verb = "일용직 부르기" if call else "결근 날 발주 줄이기"
    head, _, rest = desc.partition("). ")
    if not rest:  # 모델이 직접 부른 승인 요청 (설명이 기본 문구)
        who = f"{_md(args.get('date'))} 결근" if args.get("date") else "긴급 결근"
        return {"sentence": f"{verb}: {who}", "detail": ""}
    money = _WON.findall(rest)
    amount = _won(money[0].replace(",", "")) if money else ""
    detail = re.sub(r"\s*\(?약 [\d,]+원( 절약)?\)?", "", rest).strip()
    return {
        "sentence": f"{verb}: {head})",
        "detail": _first_line(detail, 120),
        "cost": amount if call else "",
        "protect": "" if call else amount,
    }


def _describe_schedule(args: dict[str, Any], draft_lookup: DraftLookup | None) -> dict[str, str]:
    draft = None
    if draft_lookup and args.get("draft_id"):
        try:
            draft = draft_lookup(str(args["draft_id"]))
        except Exception:  # noqa: BLE001 — 초안을 못 읽어도 브리핑은 나와야 한다
            draft = None
    message = _first_line(args.get("message_to_staff"), 90)
    if not draft:
        return {"sentence": "근무표를 직원들에게 공지하기", "detail": message}
    calls = draft.get("call_suggestions") or []
    cost = sum(float(c.get("estimated_cost_krw") or 0) for c in calls)
    if draft.get("kind") == "urgent_absence":
        head = _first_line((draft.get("urgent") or {}).get("head"), 70) or "긴급 결근 대타"
        notify = (draft.get("urgent") or {}).get("notify_only") or []
        who = f" — {len(notify)}명에게만 알림" if notify else ""
        detail = f"대타로 못 채운 {len(calls)}칸은 일용직을 불러야 해요" if calls else ""
        return {
            "sentence": f"결근 대타 공지: {head}{who}",
            "detail": detail or message,
            "cost": _won(cost) if calls else "",
        }
    week = draft.get("week_start")
    done = len(draft.get("reflected_requests") or [])
    unmet = len(draft.get("unmet_requests") or [])
    parts = [f"직원 요청 {done}건 반영"] if done else []
    if unmet:
        parts.append(f"{unmet}건은 못 들어줌")
    if calls:
        parts.append(f"빈 칸 {len(calls)}개는 일용직 호출 약 {_won(cost)}")
    week_txt = f"{_md(week)}부터 한 주" if week else "다음 주"
    return {
        "sentence": f"{week_txt} 근무표 공지하기" + (f" ({', '.join(parts)})" if parts else ""),
        "detail": message,
        "cost": _won(cost) if calls else "",
    }


# ---- 브리핑 한 장 ------------------------------------------------------------------------


def build_briefing(
    *,
    owner_name: str,
    store_name: str,
    now: datetime,
    waiting_runs: list[dict[str, Any]],
    records: list[dict[str, Any]],
    events: list[dict[str, Any]],
    draft_lookup: DraftLookup | None = None,
) -> dict[str, Any]:
    """화면·카톡 공용 브리핑.

    waiting_runs: 승인 대기 실행 [{id, title, pending: [{name, args, description}]}]
    records: 실행 기록(RunRecord dict) — 최근 24시간 결과물을 '보낼 문자'로
    events: 캘린더 일정 요약 — 3일 안, 손님 수 ±10% 이상만
    """
    asks = []
    for run in waiting_runs:
        lines = [describe_request(r, draft_lookup) for r in run.get("pending") or []]
        if not lines:
            continue
        asks.append(
            {
                "run_id": run.get("id"),
                "title": run.get("title") or "",
                "feature": next((x["feature"] for x in lines if x["feature"]), ""),
                "lines": lines,
            }
        )

    since = now - timedelta(hours=READY_HOURS)
    ready = []
    for rec in records:
        at = _parse_dt(rec.get("recorded_at"))
        if at is None or at < since:
            continue
        for d in rec.get("deliverables") or []:
            if d.get("kind") in ("order", "notice") and d.get("text"):
                ready.append({**d, "at": rec.get("recorded_at")})
    ready.sort(key=lambda d: str(d.get("at")), reverse=True)

    heads_up = []
    today = now.date()
    for e in events:
        if e.get("status") == "cancelled":
            continue
        day = _parse_dt(e.get("start"))
        if day is None or not (today <= day.date() <= today + timedelta(days=HEADS_UP_DAYS)):
            continue
        impact = _impact(e)
        if abs(impact) < IMPACT_NOTICE_PCT:
            continue
        heads_up.append(
            {
                "date": day.date().isoformat(),
                "title": e.get("title", ""),
                "impact_pct": impact,
                "sentence": _event_sentence(day.date(), today, e.get("title", ""), impact),
            }
        )
    heads_up.sort(key=lambda h: h["date"])

    headline = _headline(len(asks), len(ready), len(heads_up))
    greeting = _greeting(owner_name, now)
    briefing = {
        "generated_at": now.isoformat(timespec="seconds"),
        "store_name": store_name,
        "greeting": greeting,
        "headline": headline,
        "asks": asks,
        "ready": ready,
        "heads_up": heads_up,
    }
    briefing["text"] = to_text(briefing)
    return briefing


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        try:
            dt = datetime.combine(date.fromisoformat(str(value)[:10]), datetime.min.time())
        except ValueError:
            return None
    return dt.replace(tzinfo=None)


def _impact(e: dict[str, Any]) -> float:
    vals = [e.get(k) for k in ("demand_impact_pct", "dine_in_impact_pct", "delivery_impact_pct")]
    nums = [float(v) for v in vals if isinstance(v, int | float) and not isinstance(v, bool)]
    return max(nums, key=abs) if nums else 0.0


def _event_sentence(day: date, today: date, title: str, impact: float) -> str:
    when = {0: "오늘", 1: "내일", 2: "모레"}.get((day - today).days, _md(day))
    if impact > 0:
        tip = "재료·인원 넉넉히"
        move = f"손님 {impact:.0f}% 늘 것 같아요"
    else:
        tip = "발주 조금 줄이기"
        move = f"손님 {abs(impact):.0f}% 줄 것 같아요"
    return f"{when} {title} — {move}. {tip}."


def _headline(asks: int, ready: int, heads: int) -> str:
    parts = []
    if asks:
        parts.append(f"결정하실 일 {asks}개")
    if ready:
        parts.append(f"보낼 문자 {ready}통")
    if heads:
        parts.append(f"미리 알아 둘 일정 {heads}개")
    if not parts:
        return "오늘은 신경 쓰실 일이 없어요. 평소처럼 하시면 돼요."
    return "오늘 챙기실 것: " + " · ".join(parts)


def to_text(b: dict[str, Any]) -> str:
    """카톡 한 통으로 붙여 넣을 본문."""
    lines = [
        f"[{b['store_name']} 비서]" if b.get("store_name") else "[사장님 비서]",
        b["greeting"],
        b["headline"],
    ]
    if b["asks"]:
        lines += ["", "✅ 결정하실 일"]
        n = 0
        for a in b["asks"]:
            for line in a["lines"]:
                n += 1
                lines.append(f"{n}. {line['sentence']}")
                if line.get("detail"):
                    lines.append(f"   {line['detail']}")
        lines.append("→ 비서 화면에서 '승인'만 누르시면 돼요.")
    if b["ready"]:
        lines += ["", "📨 보낼 문자 (복사해서 보내기)"]
        lines += [f"- {d.get('title')} → {d.get('to')}" for d in b["ready"]]
    if b["heads_up"]:
        lines += ["", "📅 미리 알아 둘 일"]
        lines += [f"- {h['sentence']}" for h in b["heads_up"]]
    return "\n".join(lines)
