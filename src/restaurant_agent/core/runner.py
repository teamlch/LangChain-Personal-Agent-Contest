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
    def __init__(self, agent, event: Event, features: Sequence[Feature] | None = None) -> None:
        self.agent = agent
        self.event = event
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
        self.pending = []
        if self._followups:
            followups, self._followups = self._followups, []
            for f, d in zip(followups, decisions, strict=True):
                call = {"name": f.name, "agent": "followup", "args": f.args}
                if d["type"] == "approve":
                    f.execute()
                    call |= {"status": "ok", "output": "사장님 승인 후 실행"}
                else:
                    call |= {"status": "rejected", "output": d.get("message", "")}
                self.trace.calls.append(call)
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
        self._followups = [
            f
            for feature in self.features
            if feature.followups
            for f in feature.followups(self.started_at)
        ]
        if not self._followups:
            return None
        self.pending = [f.request() for f in self._followups]
        return self.pending

    def record(self) -> RunRecord:
        messages = (self._result or {}).get("messages", [])
        # 추론 모델(gpt-6-luna 등)은 content 가 [reasoning, text] 블록 목록이라 .text 로 본문만 꺼낸다
        final = messages[-1].text if messages else ""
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
        return RunRecord(
            event_id=self.event.id,
            event_type=self.event.type,
            thread_id=self.thread_id,
            outcome=outcome,
            final_answer=final,
            headline="" if outcome in ("no_action", "duplicate") else from_text(final).headline(),
            tool_calls=tool_calls,
            approvals=self.approvals,
        )
