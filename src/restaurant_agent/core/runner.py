"""이벤트 1건 실행: 에이전트 호출 → (승인 대기) → 재개 → 실행 기록.

CLI(터미널에서 바로 묻기)와 웹 API(화면에서 승인 버튼)가 같은 흐름을 쓰도록 단계별로 나눴다.

    run = EventRun(agent, event)
    pending = run.start()            # 승인이 필요하면 action_requests, 아니면 None
    while pending:
        pending = run.resume(decisions)
    record = run.record()
"""

from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.types import Command

from restaurant_agent.core.agent import NO_ACTION_MARKER
from restaurant_agent.core.events import Event
from restaurant_agent.core.runlog import RunRecord

APPROVE = {"type": "approve"}


def reject(message: str = "사장님이 승인을 거절했습니다.") -> dict[str, str]:
    return {"type": "reject", "message": message}


class EventRun:
    def __init__(self, agent, event: Event) -> None:
        self.agent = agent
        self.event = event
        self.thread_id = f"{event.id}-{uuid.uuid4().hex[:8]}"
        self.config = {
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
        self.pending = []
        return self._step(self.agent.invoke(Command(resume={"decisions": decisions}), self.config))

    def _step(self, result: dict[str, Any]) -> list[dict[str, Any]] | None:
        self._result = result
        interrupts = result.get("__interrupt__")
        if interrupts:
            self.pending = list(interrupts[0].value["action_requests"])
            return self.pending
        return None

    def record(self) -> RunRecord:
        messages = (self._result or {}).get("messages", [])
        # 추론 모델(gpt-6-luna 등)은 content 가 [reasoning, text] 블록 목록이라 .text 로 본문만 꺼낸다
        final = messages[-1].text if messages else ""
        tool_calls = [
            {"name": c["name"], "args": c["args"]}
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
            tool_calls=tool_calls,
            approvals=self.approvals,
        )
