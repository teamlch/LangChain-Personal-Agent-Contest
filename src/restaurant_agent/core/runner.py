"""이벤트 1건 실행: 에이전트 호출 → (승인 대기) → 재개 → 실행 기록.

CLI(터미널에서 바로 묻기)와 웹 API(화면에서 승인 버튼)가 같은 흐름을 쓰도록 단계별로 나눴다.

    run = EventRun(agent, event)
    pending = run.start()            # 승인이 필요하면 action_requests, 아니면 None
    while pending:
        pending = run.resume(decisions)
    record = run.record()

에이전트가 끝나면 각 기능의 followups(실행 시작 시각)를 확인해, 남은 후속 조치(예: 아직 안 알린 새 일정)가
있으면 그것도 같은 방식으로 승인을 받는다. 승인 판단은 모델이 아니라 사장님이 한다.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.types import Command

from restaurant_agent.core import deliverable
from restaurant_agent.core.agent import NO_ACTION_MARKER
from restaurant_agent.core.events import Event
from restaurant_agent.core.feature import Feature, Followup, discover_features
from restaurant_agent.core.notify import from_text
from restaurant_agent.core.runlog import RunRecord
from restaurant_agent.core.trace import ToolTrace

APPROVE = {"type": "approve"}


def reject(message: str = "사장님이 승인을 거절했습니다.") -> dict[str, str]:
    return {"type": "reject", "message": message}


class EventRun:
    def __init__(
        self,
        agent,
        event: Event,
        features: Sequence[Feature] | None = None,
        store_name: str = "",
    ) -> None:
        self.agent = agent
        self.event = event
        self.store_name = store_name  # 결과물 문장에 쓰는 가게 이름
        self.deliverables: list[dict[str, Any]] = []
        # 에이전트가 끝난 뒤 받은 승인(후속 조치)의 결과. 최종 보고는 그 전에 쓰였으므로 기록에 덧붙인다
        self.after: list[dict[str, Any]] = []
        self.features = list(features) if features is not None else discover_features()
        self.started_at = datetime.now(UTC)
        self._followups: list[Followup] = []
        self._followups_checked = False
        self.thread_id = f"{event.id}-{uuid.uuid4().hex[:8]}"
        # 하위 에이전트의 도구 호출까지 남기려고 콜백을 건다 (콜백은 하위 실행으로 전파된다)
        self.trace = ToolTrace()
        self.config = {
            "callbacks": [self.trace],
            "configurable": {"thread_id": self.thread_id},
            "metadata": {"event_id": event.id, "event_type": event.type},
            "tags": [event.feature],
        }
        self.approvals: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self._result: dict[str, Any] | None = None

    # ---- 서버를 다시 켜도 승인 대기를 이어 가기 위한 저장·복원 ----------------------------
    # 대화 상태는 체크포인터(core/checkpoint.FileSaver)에, 여기서는 그 밖의 진행 상태만 남긴다.

    def snapshot(self) -> dict[str, Any]:
        calls = self.trace.calls
        waiting = {
            k: i for k, c in self.trace._waiting.items() for i, x in enumerate(calls) if x is c
        }
        return {
            "event": self.event.model_dump(mode="json"),
            "thread_id": self.thread_id,
            "started_at": self.started_at.isoformat(),
            "store_name": self.store_name,
            "approvals": self.approvals,
            "pending": self.pending,
            "deliverables": self.deliverables,
            "after": self.after,
            "followups_pending": bool(self._followups),
            "calls": calls,
            "waiting": waiting,
            "keep_full": sorted(self.trace.keep_full),
        }

    @classmethod
    def restore(
        cls, agent, data: dict[str, Any], features: Sequence[Feature] | None = None
    ) -> EventRun:
        """snapshot() 으로 남긴 실행을 같은 체크포인터를 쓰는 에이전트로 되살린다."""
        run = cls(agent, Event.model_validate(data["event"]), features, data.get("store_name", ""))
        run.thread_id = data["thread_id"]
        run.config["configurable"]["thread_id"] = run.thread_id
        run.started_at = datetime.fromisoformat(data["started_at"])
        run.approvals = list(data.get("approvals", []))
        run.deliverables = list(data.get("deliverables", []))
        run.after = list(data.get("after", []))
        run.trace.calls = list(data.get("calls", []))
        run.trace._waiting = {k: run.trace.calls[i] for k, i in data.get("waiting", {}).items()}
        run.trace.keep_full = set(data.get("keep_full", []))
        run._result = dict(agent.get_state(run.config).values)
        if data.get("followups_pending"):
            # 후속 조치(execute 함수)는 저장할 수 없어 다시 만든다. 그사이 처리됐으면 빈다.
            run._followups_checked = False
            run.pending = []
            run._check_followups()
        else:
            run._followups_checked = True
            run.pending = list(data.get("pending", []))
        return run

    @property
    def done(self) -> bool:
        return self._result is not None and not self.pending

    def start(self) -> list[dict[str, Any]] | None:
        prompt = {"messages": [{"role": "user", "content": self.event.to_prompt()}]}
        return self._step(self.agent.invoke(prompt, self.config))

    def resume(self, decisions: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        if len(decisions) != len(self.pending):
            raise ValueError(f"결정 {len(decisions)}개, 승인 요청 {len(self.pending)}개")
        self.approvals.extend(
            {"action": r, "decision": d} for r, d in zip(self.pending, decisions, strict=True)
        )
        if not self._followups:
            agent = self.trace.waiting_agent()
            for r, d in zip(self.pending, decisions, strict=True):
                self.trace.add_decision(r["name"], r.get("args", {}), agent, d)
                if d["type"] != "reject":
                    self.trace.keep_full.add(r["name"])
        self.pending = []
        if self._followups:
            followups, self._followups = self._followups, []
            for f, d in zip(followups, decisions, strict=True):
                call = {"name": f.name, "agent": "followup", "args": f.args}
                made = None
                if d["type"] == "approve":
                    out = f.execute()
                    call |= {"status": "ok", "output": "사장님 승인 후 실행"}
                    cards = deliverable.build_all(f.name, f.args, out, self.store_name)
                    self.deliverables.extend(cards)
                    made = _summary(f.name, cards)
                else:
                    call |= {"status": "rejected", "output": d.get("message", "")}
                self.after.append(
                    {"name": f.name, "approved": d["type"] == "approve", "deliverable": made}
                )
                self.trace.calls.append(call)
            # 거절한 후속 조치에 대안이 있으면 이어서 묻는다 (예: 일용직 호출 거절 → 줄인 발주서)
            rejected_now = [
                f for f, d in zip(followups, decisions, strict=True) if d["type"] == "reject"
            ]
            nxt = _expand(rejected_now, self._rejected_names())
            if nxt:
                self._followups = nxt
                self.pending = [f.request() for f in nxt]
                return self.pending
            return None
        return self._step(self.agent.invoke(Command(resume={"decisions": decisions}), self.config))

    def _step(self, result: dict[str, Any]) -> list[dict[str, Any]] | None:
        self._result = result
        interrupts = result.get("__interrupt__")
        if interrupts:
            self.pending = list(interrupts[0].value["action_requests"])
            return self.pending
        return self._check_followups()

    def _check_followups(self) -> list[dict[str, Any]] | None:
        if self._followups_checked:
            return None
        self._followups_checked = True
        # 이번 실행에서 사장님이 이미 거절한 도구는 후속 조치로 다시 묻지 않는다
        # (예: 모델이 올린 근무표 공지를 거절했는데 끝나고 또 "공지할까요?"가 뜨는 것 방지)
        # 거절한 도구에 대안(fallback)이 있으면 그 대안을 대신 묻는다
        self._followups = _expand(
            [
                f
                for feature in self.features
                if feature.followups
                for f in feature.followups(self.started_at)
            ],
            self._rejected_names(),
        )
        if not self._followups:
            return None
        self.pending = [f.request() for f in self._followups]
        return self.pending

    def _rejected_names(self) -> set[str]:
        return {a["action"]["name"] for a in self.approvals if a["decision"]["type"] == "reject"}

    def record(self) -> RunRecord:
        messages = (self._result or {}).get("messages", [])
        # 추론 모델(gpt-6-luna 등)은 content 가 [reasoning, text] 블록 목록이라 .text 로 본문만 꺼낸다
        final = messages[-1].text if messages else ""
        made = list(self.deliverables)
        for c in self.trace.calls:
            if "result" in c:
                made.extend(
                    deliverable.build_all(
                        c["name"], c.get("args", {}), c.pop("result"), self.store_name
                    )
                )
        self.deliverables = made
        tool_calls = self.trace.calls or [
            {"name": c["name"], "agent": "main", "args": c["args"]}
            for m in messages
            if isinstance(m, AIMessage)
            for c in m.tool_calls
        ]
        if any(a["decision"]["type"] == "reject" for a in self.approvals):
            outcome = "rejected"
        elif final.strip().startswith(NO_ACTION_MARKER):
            outcome = "no_action"
        else:
            outcome = "acted"
        final = with_after(final, self.after)
        return RunRecord(
            event_id=self.event.id,
            event_type=self.event.type,
            thread_id=self.thread_id,
            outcome=outcome,
            final_answer=final,
            headline="" if outcome in ("no_action", "duplicate") else from_text(final).headline(),
            tool_calls=tool_calls,
            approvals=self.approvals,
            deliverables=made,
            occurred_at=self.event.occurred_at.isoformat(),
        )


def _expand(followups: list[Followup], rejected: set[str], depth: int = 3) -> list[Followup]:
    """거절된 이름의 후속 조치는 빼고, 대안이 있으면 대안으로 바꾼다 (대안의 대안은 depth 까지)."""
    out: list[Followup] = []
    for f in followups:
        if f.name not in rejected:
            out.append(f)
        elif f.fallback and depth > 0:
            out.extend(_expand(f.fallback(), rejected, depth - 1))
    return out


# ---- 실행 뒤 승인 결과를 최종 보고에 반영 ----------------------------------------------
# 최종 보고는 후속 조치 승인 전에 쓰여 "공지 미발송" 같은 말이 남는다. 승인 결과로 첫 줄을 고치고
# 맨 아래에 무엇이 실행됐는지 적는다. 모델이 쓴 본문은 그대로 둔다.

_AFTER_LABEL = {
    "publish_schedule": "근무표 공지",
    "send_owner_alert": "사장님 알림",
    "apply_absence_order_cut": "결근 날 줄인 발주서",
    "request_on_call_staff": "일용직 호출 요청",
    "revert_absence_order_cut": "결근 취소 추가 발주",
}
_DONE_WORD = {
    "publish_schedule": "승인 후 공지 완료",
    "send_owner_alert": "승인 후 알림 보냄",
    "apply_absence_order_cut": "승인 후 발주 줄임",
    "request_on_call_staff": "승인 후 호출 요청",
    "revert_absence_order_cut": "승인 후 발주 되돌림",
}
_REJECT_WORD = {
    "publish_schedule": "공지 안 함(사장님 거절)",
    "send_owner_alert": "알림 안 함(사장님 거절)",
    "apply_absence_order_cut": "발주 그대로(사장님 거절)",
    "request_on_call_staff": "호출 안 함(사장님 거절)",
    "revert_absence_order_cut": "줄인 발주 유지(사장님 거절)",
}


def _summary(name: str, cards: list[dict[str, Any]]) -> dict[str, Any] | None:
    """후속 조치 1건의 결과물 요약 (최종 보고 '실행 뒤 사장님 결정' 줄에 쓴다)."""
    if len(cards) <= 1:
        return cards[0] if cards else None
    to = ", ".join(dict.fromkeys(str(c.get("to")) for c in cards if c.get("to")))
    return {"title": _AFTER_LABEL.get(name, name), "to": to}


# 승인 전 상태를 말하는 키워드: 승인 결과와 어긋나므로 첫 줄에서 뺀다
_STALE = (
    "미발송",
    "미공지",
    "공지 전",
    "공지 안 함",
    "승인 대기",
    "확인 대기",
    "알림 전",
    "전송 전",
)


def with_after(final: str, after: list[dict[str, Any]]) -> str:
    if not after:
        return final
    lines = []
    for a in after:
        made = a.get("deliverable") or {}
        label = made.get("title") or _AFTER_LABEL.get(a["name"], a["name"])
        if a["approved"]:
            to = f" → {made['to']}" if made.get("to") else ""
            lines.append(f"- 승인: {label}{to}")
        else:
            lines.append(f"- 거절: {label} (실행하지 않음)")
    note = from_text(final)
    if note.title and final.strip().startswith(("[", "**[", "#")) and note.keywords:
        words = [k for k in note.keywords if not any(s in k for s in _STALE)]
        status = [
            (_DONE_WORD if a["approved"] else _REJECT_WORD).get(a["name"], "")
            or ("승인 후 실행" if a["approved"] else "사장님 거절")
            for a in after
        ]
        note.keywords = list(dict.fromkeys(status)) + words
        body = note.detail
        final = note.headline() + ("\n\n" + body if body else "")
    return final.rstrip() + "\n\n**실행 뒤 사장님 결정**\n" + "\n".join(lines)
